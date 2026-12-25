#!/usr/bin/env python3
"""Build harness: turns one big prompt into a plan -> milestone -> verify -> review pipeline.

State lives in the workspace under .geepsick/ so any chat or model can resume it:
    .geepsick/spec.md     the goal + acceptance criteria
    .geepsick/plan.md     human-readable checklist
    .geepsick/state.json  machine state (milestones, done flags, review)
    .geepsick/review.md   review findings written by the review model
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time as _time
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
import intent as intent_mod  # noqa: E402
import pweb  # noqa: E402

EVENTS_LOG = "build.jsonl"

PLAN_PROMPT = """You are in BUILD mode. Do not write any code yet - first produce a build plan.

## Request
{task}

## How to plan
1. Briefly inspect the workspace (list_dir, read_file of existing key files) so the plan fits what is already there.
2. Then call the `write_plan` tool ONCE with:
   - title: a short project title
   - spec: markdown spec covering goal, pages/screens, data model, design direction, and overall acceptance criteria. Be concrete and concise (under ~250 words).
   - milestones: 3 to 8 ordered milestones. Each is small enough to finish in one focused session, names the files involved, and has a clear, testable acceptance line (e.g. "npm run build exits 0", "form validates empty email", "index.html loads with no console errors").
3. After write_plan succeeds, reply with a 2-3 line summary of the plan and STOP. Do not start implementing.
"""

MILESTONE_PROMPT = """BUILD mode - milestone {mid} of {total}: {title}

Project: {project}
Spec: read .geepsick/spec.md if you need details. Full plan: .geepsick/plan.md.

Details: {details}
Acceptance criteria: {acceptance}

Implement ONLY this milestone now, directly in the workspace with your tools. Verify it yourself (run build/tests, check the HTML, read files back). When the acceptance criteria are met, reply with a short report of what you changed and what you ran. Do not work on later milestones.
"""

REVIEW_PROMPT = """You are the REVIEWER for the project in this workspace (a seperate pair of eyes - do not implement anything yet).

Project: {project}

Read the important files (and .geepsick/spec.md), then look for REAL problems the builder missed:
- broken logic or JS errors, bad links, missing assets
- responsiveness/layout issues, accessibility basics
- security issues (unsafe eval, exposed keys, XSS), performance red flags
- acceptance criteria from the spec that are not actually met

Write your findings to `.geepsick/review.md` with `write_file` in this exact shape:
# Review
## Issues
- one bullet per concrete issue: file, what is wrong, how to fix it
(or write exactly `NO ISSUES` under the heading if the project is clean)

Then reply with 2-3 lines summarizing the review. Keep issues realistic and actionable - no nitpicks.
"""

FIX_PROMPT = """BUILD mode - fix milestone {mid}: Address the reviewer's findings.

Read `.geepsick/review.md` and fix every real issue it lists, then verify the project still builds / loads cleanly. Reply short when done.
"""

ADJUST_PROMPT = """BUILD mode - follow-up change on the existing project.

Project: {project}
Request: {request}

This is a change to the project already in this workspace - it was built (or is being built) from the plan in `.geepsick/`.

How to handle it:
1. Inspect the relevant existing files first (list_dir / read_file / grep) - never guess what is already there.
2. Make the smallest complete change with edit_file (or write_file for brand-new files) that satisfies the request.
3. Verify with the cheapest useful check (run the build or a syntax check, read the changed file back).
4. Reply short: what changed, which files, how to verify. Do not re-plan the whole project, do not redo finished work, do not rewrite files you did not need to touch.
"""

# Intent routing lives in intent.py (shared with agent.py and bridge.py).
ROUTER_PROMPT = intent_mod.ROUTER_PROMPT
heuristic_intent = intent_mod.heuristic_intent


def _now() -> str:
    return _time.strftime("%Y-%m-%d %H:%M:%S")


class BuildSession:
    def __init__(
        self,
        cfg: dict[str, Any],
        workspace: Path,
        model: str,
        auto_yes: bool,
        emit: Callable[[str, dict[str, Any]], None],
        event_cb: Callable[[str, dict[str, Any]], None],
        confirm: Callable[[str], bool] | None,
        request_approval: Callable[[dict[str, Any]], bool],
        get_preview_errors: Callable[[], list[str]] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        pause_check: Callable[[], bool] | None = None,
        provider: str = "perplexity",
    ):
        self.cfg = cfg
        self.provider = (provider or "perplexity").strip().lower()
        self.workspace = Path(workspace).resolve()
        self.model = model
        self.auto_yes = auto_yes
        self.emit = emit                    # build-channel events -> UI
        self.event_cb = event_cb            # agent-channel events -> UI
        self.confirm = confirm
        self.request_approval = request_approval
        self.get_preview_errors = get_preview_errors or (lambda: [])
        self.cancel_check = cancel_check or (lambda: False)
        self.pause_check = pause_check or (lambda: False)
        self.paused = False
        self.agent: agent_mod.Agent | None = None
        self._log_path = self.workspace / ".geepsick" / EVENTS_LOG

    # ------------------------------------------------------------ state
    @property
    def geepsick_dir(self) -> Path:
        return self.workspace / ".geepsick"

    def load_state(self) -> dict[str, Any] | None:
        f = self.geepsick_dir / "state.json"
        if not f.is_file():
            return None
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("milestones"), list):
                return data
        except (OSError, ValueError):
            pass
        return None

    def save_state(self, state: dict[str, Any]) -> None:
        self.geepsick_dir.mkdir(exist_ok=True)
        state["updated"] = _now()
        (self.geepsick_dir / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        lines = [f"# Plan — {state.get('title', 'Project')}", ""]
        for m in state["milestones"]:
            mark = "x" if m.get("done") else " "
            lines.append(f"- [{mark}] **{m['id']}** {m['title']} — acceptance: {m['acceptance']}")
            if m.get("details"):
                lines.append(f"  {m['details']}")
        (self.geepsick_dir / "plan.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def log(self, kind: str, **data: Any) -> None:
        try:
            self.geepsick_dir.mkdir(exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": _now(), "kind": kind, **data}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------ checkpoints (git, fallback to copies)
    def _git(self, *args: str) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.workspace), "-c", "user.name=geepsick", "-c", "user.email=geepsick@local", *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            return proc.returncode, (proc.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    def ensure_repo(self) -> bool:
        """git init the workspace (once) and keep .geepsick/ out of commits. True if git is usable."""
        rc, out = self._git("rev-parse", "--is-inside-work-tree")
        if rc != 0 or "true" not in out:
            rc, out = self._git("init", "-q")
            if rc != 0:
                return False
        # add all existing files to .git/info/exclude if not already there
        git_dir = self.workspace / ".git"
        exclude = git_dir / "info" / "exclude"
        try:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            current = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
            if ".geepsick/" not in current:
                exclude.write_text(current + ("\n" if current and not current.endswith("\n") else "") + ".geepsick/\n", encoding="utf-8")
        except OSError:
            pass
        return True

    def checkpoint(self, label: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Snapshot the workspace: a git commit when possible, else a copied folder."""
        if self.ensure_repo():
            rc, out = self._git("add", "-A")
            rc2, out2 = self._git("commit", "-q", "-m", f"geepsick: {label}", "--allow-empty")
            if rc == 0 and rc2 == 0:
                rc3, sha = self._git("rev-parse", "--short", "HEAD")
                cp = {"type": "git", "sha": sha if rc3 == 0 else "", "label": label, "at": _now()}
                self.emit("checkpoint", cp)
                return cp
            return {"type": "git-error", "error": (out or out2)[:200], "label": label, "at": _now()}
        # fallback: folder copy
        try:
            stamp = _time.strftime("%Y%m%d-%H%M%S")
            dest = self.geepsick_dir / "checkpoints" / stamp
            shutil.copytree(
                self.workspace, dest, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git", ".geepsick", "node_modules", "__pycache__", ".venv", "dist"),
            )
            cp = {"type": "copy", "path": str(dest), "label": label, "at": _now()}
            self.emit("checkpoint", cp)
            return cp
        except OSError as exc:
            return {"type": "error", "error": str(exc), "label": label, "at": _now()}

    def changed_files(self, since_sha: str | None) -> int:
        if since_sha:
            self._git("add", "-A")
            rc, out = self._git("diff", "--cached", "--name-only", since_sha)
            if rc == 0:
                return len([x for x in out.splitlines() if x.strip()])
        rc, out = self._git("status", "--porcelain")
        return len([x for x in out.splitlines() if x.strip()]) if rc == 0 else -1

    # ------------------------------------------------------------ agent factory
    def _make_brain(self, model: str) -> Any:
        if self.provider == "deepseek":
            return agent_mod.DSBrain(self.cfg, model, None)
        return agent_mod.WebBrain(self.cfg, model, None)

    def _new_agent(self, include_plan: bool, model: str | None = None, title: str = "",
                   answer_mode: bool = False, project_context: str = "") -> agent_mod.Agent:
        cfg = self.cfg
        mdl = model or self.model
        brain = self._make_brain(mdl)
        agent = agent_mod.Agent(
            cfg, self.workspace, brain, auto_yes=self.auto_yes,
            on_event=self.event_cb, confirm=self.confirm, include_plan=include_plan,
            task_title=title[:80],
            cancel_check=self.cancel_check,
            pause_check=lambda: bool(self.paused or self.pause_check()),
            answer_mode=answer_mode,
            project_context=project_context,
        )
        self.agent = agent
        return agent

    # ------------------------------------------------------------ intent routing
    def project_context(self, state: dict[str, Any] | None) -> str:
        """Compact, bounded snapshot of the project for answer turns (no tools needed)."""
        st = state or {}
        parts: list[str] = []
        parts.append("Project: " + str(st.get("title") or "this workspace"))
        spec = str(st.get("spec") or "").strip()
        if spec:
            parts.append("## Spec\n" + spec[:2500])
        ms = st.get("milestones") or []
        if ms:
            lines = []
            for m in ms:
                mark = "done" if m.get("done") else "pending"
                lines.append(f"- {m.get('id') or '?'} {m.get('title') or ''} [{mark}]")
            parts.append("## Milestones\n" + "\n".join(lines)[:1500])
        try:
            entries = sorted(
                (p.name + ("/" if p.is_dir() else "")) for p in self.workspace.iterdir()
                if not p.name.startswith(".") and p.name not in ("node_modules", "__pycache__")
            )
        except OSError:
            entries = []
        parts.append("## Top-level files\n" + (", ".join(entries[:60]) or "(empty workspace)"))
        for name, cap in (("README.md", 1800), ("readme.md", 1800), ("package.json", 1200),
                          ("index.html", 1200), ("pyproject.toml", 800), ("requirements.txt", 600)):
            f = self.workspace / name
            if f.is_file():
                try:
                    parts.append(f"## {name} (excerpt)\n" + f.read_text(encoding="utf-8", errors="replace")[:cap])
                except OSError:
                    pass
        return "\n\n".join(parts)[:7000]

    def recent_qa(self, limit: int = 3) -> str:
        """Last few answered questions (question + answer excerpt) so follow-up questions keep context."""
        rows: list[dict[str, Any]] = []
        try:
            for line in self._log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("kind") == "answer" and obj.get("answer"):
                    rows.append(obj)
        except OSError:
            return ""
        rows = rows[-limit:]
        if not rows:
            return ""
        parts = ["## Earlier questions (for continuity)"]
        for r in rows:
            parts.append("Q: " + str(r.get("question") or "").strip()[:300])
            parts.append("A: " + " ".join(str(r.get("answer") or "").split())[:600])
        return "\n".join(parts)

    def classify_intent(self, text: str, state: dict[str, Any] | None) -> str:
        """'answer' for questions/info in build mode, 'build' when tools should run."""
        quick = heuristic_intent(text)
        if quick:
            return quick
        # Ambiguous: ask the model with a strict one-word router. Any failure falls back to
        # BUILD, because silently answering a change request with no action is the worse miss.
        try:
            brain = self._make_brain(self.model)
            out, _native = brain.send(ROUTER_PROMPT.format(
                project=str((state or {}).get("title") or "workspace"),
                text=text.strip()[:600],
            ))
            verdict = intent_mod.parse_route_reply(out)
            if verdict:
                self.log("route", text=text[:200], verdict=verdict, via="model")
                return verdict
        except (pweb.Cancelled,):
            raise
        except Exception:  # noqa: BLE001
            pass
        return "build"

    def answer_phase(self, question: str, state: dict[str, Any]) -> None:
        """Build-mode question: plain-text answer from project context, no tool calls."""
        self.emit("phase", {"phase": "answering", "label": "Answering from the project"})
        ctx = self.project_context(state)
        qa = self.recent_qa(3)
        if qa:
            ctx = (ctx + "\n\n" + qa)[:8500]
        agent = self._new_agent(
            include_plan=False,
            title="Q: " + " ".join(question.split())[:60],
            answer_mode=True,
            project_context=ctx,
        )
        answer = agent.run(question)
        if self.cancel_check():
            raise pweb.Cancelled("cancelled by user")
        if answer is None:
            self.emit("build_done", {"ok": False, "answered": True, "reason": "the answer failed"})
            return
        self.log("answer", question=question[:240], answer=answer[:1500])
        self.emit("build_done", {"ok": False, "answered": True, "reason": ""})

    def adjust_phase(self, request: str, state: dict[str, Any]) -> None:
        """Build-mode follow-up change on a finished project: use tools, checkpoint, keep the plan."""
        self.emit("phase", {"phase": "adjust", "label": "Applying your change to the project"})
        self.checkpoint("before follow-up: " + " ".join(request.split())[:50], state)
        agent = self._new_agent(include_plan=True, title="Change: " + " ".join(request.split())[:60])
        result = agent.run(ADJUST_PROMPT.format(project=str(state.get("title") or "project"), request=request))
        if self.cancel_check():
            raise pweb.Cancelled("cancelled by user")
        ok = result is not None
        self.checkpoint("after follow-up: " + " ".join(request.split())[:50], state)
        self.log("adjust", request=request[:240], ok=ok)
        done = sum(1 for m in state.get("milestones", []) if m.get("done"))
        total = len(state.get("milestones", []))
        self.emit("build_done", {
            "ok": ok, "adjusted": True, "done": done, "total": total,
            "title": state.get("title") or "", "reason": "" if ok else "the agent did not finish the change",
        })

    # ------------------------------------------------------------ phases
    def plan_phase(self, task: str, state: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Ask a model to inspect the workspace and call write_plan. Returns the state or None on failure."""
        self.emit("phase", {"phase": "planning", "label": "Planning the build"})
        agent = self._new_agent(include_plan=True, title="Build: " + " ".join(task.split())[:60])
        agent.stop_after_tool = "write_plan"
        t0 = _time.time()
        agent.run(PLAN_PROMPT.format(task=task))
        if self.cancel_check():
            raise pweb.Cancelled("cancelled by user")
        state = self.load_state()
        if not state:
            self.emit("phase", {"phase": "plan_failed", "label": "Planning failed: the model did not call write_plan"})
            return None
        state.setdefault("request", task)
        state["model"] = self.model
        state.setdefault("done", False)
        self.save_state(state)
        self.log("plan", title=state.get("title"), milestones=len(state["milestones"]), seconds=round(_time.time() - t0, 1))
        self.emit("plan", {
            "title": state.get("title"), "spec": state.get("spec"), "milestones": state["milestones"],
            "chat": agent.chat_info(), "seconds": round(_time.time() - t0, 1),
        })
        return state

    def _progress_payload(self, state: dict[str, Any], phase: str, **extra: Any) -> dict[str, Any]:
        ms = state.get("milestones", [])
        done = sum(1 for m in ms if m.get("done"))
        return {"phase": phase, "total": len(ms), "done": done,
                "title": state.get("title", ""), "milestones": ms, **extra}

    def run_milestone(self, state: dict[str, Any], idx: int) -> bool:
        """Run one milestone. Returns True when it is done."""
        ms = state["milestones"]
        m = ms[idx]
        if m.get("done"):
            return True
        if self.cancel_check():
            return False
        self.emit("phase", {"phase": "milestone", "label": f"{m['id']} · {m['title']}",
                            "index": idx, **self._progress_payload(state, "milestone")})
        before = self.checkpoint(f"before {m['id']}: {m['title']}", state)
        sha = before.get("sha") if before.get("type") == "git" else None
        self.emit("milestone_start", self._progress_payload(state, "milestone", index=idx, milestone=m))

        agent = self._new_agent(include_plan=True, title=f"{m['id']} · {m['title']}")
        total = len(ms)
        prompt = MILESTONE_PROMPT.format(
            mid=m["id"], total=total, title=m["title"], project=state.get("title", ""),
            details=m.get("details") or "(see plan)", acceptance=m["acceptance"],
        )
        result = agent.run(prompt)
        errors = self.get_preview_errors() or []

        # If the live preview reported console errors, give the same agent one focused chance to fix them.
        if result is not None and errors and not self.cancel_check():
            self.emit("phase", {"phase": "verify", "label": f"{m['id']} · fixing {len(errors)} preview error(s)"})
            fix_msg = ("The live preview of index.html reported these browser errors:\n" + "\n".join(f"- {e}" for e in errors[:12])
                       + "\nFix them now with your tools, then reply short.")
            result = agent.run(fix_msg)
            errors = self.get_preview_errors() or []
        changed = self.changed_files(sha) if sha else 1

        ok = result is not None and not errors and not self.cancel_check()
        if ok:
            m["done"] = True
            m.pop("failed", None)
            m.pop("note", None)
            m["checkpoint"] = before.get("sha") if before.get("type") == "git" else before.get("path", "")
            after = self.checkpoint(f"{m['id']} done: {m['title']}", state)
            m["done_sha"] = after.get("sha", "")
        else:
            m["note"] = (f"{len(errors)} preview error(s) remain" if errors else
                         ("cancelled" if self.cancel_check() else "the agent did not finish this milestone"))
        self.save_state(state)
        self.log("milestone", id=m["id"], ok=ok, changed=changed, errors=len(errors), chat=agent.chat_info())
        self.emit("milestone_end", self._progress_payload(state, "milestone_done", index=idx, milestone=m, ok=ok, changed=changed, errors=errors))
        return ok

    def review_pass(self, state: dict[str, Any]) -> dict[str, Any] | None:
        """Have a different model review the work; add one fix milestone if it finds real issues."""
        if state.get("review_done") or self.cancel_check():
            return None
        self.emit("phase", {"phase": "review", "label": "Reviewer is checking the project"})
        chain = [self.model] + [m for m in (self.cfg.get("fallback_models") or []) if m and m != self.model]
        review_model = chain[1] if len(chain) > 1 else self.model
        agent = self._new_agent(include_plan=False, model=review_model, title="Review · " + str(state.get("title") or "project")[:60])
        agent.run(REVIEW_PROMPT.format(project=state.get("title", "")))
        if self.cancel_check():
            raise pweb.Cancelled("cancelled by user")
        review_file = self.geepsick_dir / "review.md"
        review = ""
        try:
            review = review_file.read_text(encoding="utf-8") if review_file.is_file() else ""
        except OSError:
            pass
        state["review_done"] = True
        issues_text = review.split("## Issues", 1)[1] if "## Issues" in review else review
        bullets = [ln.strip() for ln in issues_text.splitlines() if ln.strip().startswith(("-", "*"))]
        clean = ("NO ISSUES" in issues_text.upper()) or not bullets
        self.log("review", clean=clean, bullets=len(bullets), model=review_model)
        self.emit("review", {"clean": clean, "issues": bullets[:12], "model": review_model,
                             "text": review[:4000], "chat": agent.chat_info()})
        if clean:
            return None
        fix_id = f"M{len(state['milestones']) + 1}"
        m = {"id": fix_id, "title": "Fix the reviewer's findings", "details": "See .geepsick/review.md",
             "acceptance": "every issue in .geepsick/review.md is fixed and the project still builds/loads", "done": False}
        state["milestones"].append(m)
        self.save_state(state)
        self.emit("plan", {"title": state.get("title"), "spec": state.get("spec"), "milestones": state["milestones"],
                           "chat": agent.chat_info(), "added": m["id"]})
        return m

    def run(self, task: str | None = None) -> None:
        """Full build: plan (new or loaded) -> approval -> milestones -> review -> done."""
        try:
            state = self.load_state()
            if task is not None:
                has_plan = bool(state and (state.get("title") or state.get("milestones")))
                if has_plan:
                    intent = self.classify_intent(task, state)
                    if intent == "answer":
                        self.answer_phase(task, state)
                        return
                    if state.get("done") or not state.get("milestones"):
                        self.adjust_phase(task, state)
                        return
                state = self.plan_phase(task, state)
                if not state:
                    self.emit("build_done", {"ok": False, "reason": "planning failed"})
                    return
            if not state:
                self.emit("build_done", {"ok": False, "reason": "no plan to build"})
                return
            approved = True if task is None else self.request_approval(state)
            if not approved:
                self.save_state(state)
                if self.cancel_check():
                    self.emit("build_done", {"ok": False, "reason": "cancelled"})
                else:
                    self.emit("build_done", {"ok": False, "reason": "plan rejected", "rejected": True})
                return
            self._run_remaining(state)
        except pweb.Cancelled:
            self.emit("build_done", {"ok": False, "reason": "cancelled"})
        except Exception as exc:  # noqa: BLE001
            self.emit("build_done", {"ok": False, "reason": f"{type(exc).__name__}: {exc}"})
        finally:
            self.emit("phase", {"phase": "idle", "label": "Idle"})

    def _run_remaining(self, state: dict[str, Any]) -> None:
        ms = state["milestones"]
        all_ok = True
        for idx in range(len(ms)):
            if ms[idx].get("done"):
                continue
            if self.cancel_check():
                all_ok = False
                break
            ok = self.run_milestone(state, idx)
            if not ok:
                all_ok = False
                break
        if self.cancel_check():
            state["done"] = False
            self.save_state(state)
            done = sum(1 for m in state["milestones"] if m.get("done"))
            self.log("build_done", ok=False, done=done, total=len(state["milestones"]), cancelled=True)
            self.emit("build_done", {"ok": False, "reason": "cancelled", "done": done, "total": len(state["milestones"])})
            return
        if all_ok and not self.cancel_check():
            fix = self.review_pass(state)
            if fix:
                idx = len(state["milestones"]) - 1
                if not self.run_milestone(state, idx):
                    all_ok = False
        state["done"] = all_ok and all(m.get("done") for m in state["milestones"])
        self.save_state(state)
        done = sum(1 for m in state["milestones"] if m.get("done"))
        self.log("build_done", ok=state["done"], done=done, total=len(state["milestones"]))
        self.emit("build_done", {"ok": state["done"], "done": done, "total": len(state["milestones"]),
                                 "title": state.get("title")})

    def continue_build(self) -> None:
        """Resume from .geepsick/state.json without re-planning (autopilot after approval / reopen)."""
        state = self.load_state()
        if not state:
            self.emit("build_done", {"ok": False, "reason": "no plan in .geepsick/ — start a new build"})
            return
        self.run(task=None)
