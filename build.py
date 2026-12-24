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
import shutil
import subprocess
import sys
import time as _time
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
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
    ):
        self.cfg = cfg
        self.workspace = Path(workspace).resolve()
        self.model = model
        self.auto_yes = auto_yes
        self.emit = emit                    # build-channel events -> UI
        self.event_cb = event_cb            # agent-channel events -> UI
        self.confirm = confirm
        self.request_approval = request_approval
        self.get_preview_errors = get_preview_errors or (lambda: [])
        self.cancel_check = cancel_check or (lambda: False)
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
    def _new_agent(self, include_plan: bool, model: str | None = None, title: str = "") -> agent_mod.Agent:
        cfg = self.cfg
        mdl = model or self.model
        brain = agent_mod.WebBrain(cfg, mdl, None)
        agent = agent_mod.Agent(
            cfg, self.workspace, brain, auto_yes=self.auto_yes,
            on_event=self.event_cb, confirm=self.confirm, include_plan=include_plan,
            task_title=title[:80],
        )
        self.agent = agent
        return agent

    # ------------------------------------------------------------ phases
    def plan_phase(self, task: str, state: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Ask a model to inspect the workspace and call write_plan. Returns the state or None on failure."""
        self.emit("phase", {"phase": "planning", "label": "Planning the build"})
        agent = self._new_agent(include_plan=True, title="Build: " + " ".join(task.split())[:60])
        agent.stop_after_tool = "write_plan"
        t0 = _time.time()
        agent.run(PLAN_PROMPT.format(task=task))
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
            ok = self.run_milestone(state, idx)
            if not ok:
                all_ok = False
                break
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
