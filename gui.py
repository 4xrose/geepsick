#!/usr/bin/env python3
"""geepsick GUI - a tkinter front-end for the perplexity.ai-backed coding agent.

Run:   python gui.py [--dir C:\\path\\to\\project] [--model claude55sonnet]
Uses only the Python standard library (tkinter ships with Python).
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
import tkinter as tk
from tkinter import ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
import pweb  # noqa: E402

PREFS_PATH = HERE / "gui_prefs.json"

# dark palette
BG = "#14161b"
PANEL = "#1b1e25"
PANEL2 = "#232732"
EDIT = "#101216"
BORDER = "#2c3140"
FG = "#e4e7ee"
DIM = "#8a92a6"
ACCENT = "#7aa2f7"
GREEN = "#9ece6a"
YELLOW = "#e0af68"
RED = "#f7768e"
CYAN = "#7dcfff"


class GeepsickApp(tk.Tk):
    def __init__(self, cfg: dict, prefs: dict, initial_dir: str | None = None,
                 initial_model: str | None = None):
        super().__init__()
        self.cfg = cfg
        self.prefs = prefs
        self.title("geepsick  -  coding agent on perplexity.ai")
        self.geometry(str(prefs.get("geometry") or "1140x800"))
        self.minsize(940, 620)
        self.configure(bg=BG)

        # state
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.agent: agent_mod.Agent | None = None
        self.busy = False
        self.worker: threading.Thread | None = None
        self.model_rows: list[tuple[str, str]] = []
        self.display_to_id: dict[str, str] = {}
        self.id_to_display: dict[str, str] = {}
        self.chat_url = ""

        self.last_dir = str(initial_dir or prefs.get("dir") or Path.cwd())
        self.current_model = str(initial_model or prefs.get("model") or cfg.get("model") or "claude55sonnet")
        if initial_model:
            try:
                self.current_model = pweb.resolve_model(self.current_model)
            except pweb.WebError:
                pass

        self._build_style()
        self._build_ui()
        self._load_models(refresh=False)
        self._welcome()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(60, self._poll)

    # ------------------------------------------------------------ style / ui
    def _build_style(self) -> None:
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 9))
        st.configure("Dim.TLabel", background=BG, foreground=DIM, font=("Segoe UI", 9))
        st.configure("TButton", background=PANEL2, foreground=FG, bordercolor=BORDER,
                     focusthickness=0, padding=(10, 5), font=("Segoe UI", 9))
        st.map("TButton", background=[("active", "#303646"), ("disabled", PANEL)],
               foreground=[("disabled", "#5f687c")])
        st.configure("Accent.TButton", background=ACCENT, foreground="#0d1117",
                     font=("Segoe UI", 9, "bold"), padding=(16, 5))
        st.map("Accent.TButton", background=[("active", "#9ab8fb"), ("disabled", "#39445c")],
               foreground=[("disabled", "#74809a")])
        st.configure("Danger.TButton", background="#4a2330", foreground=RED, padding=(12, 5))
        st.map("Danger.TButton", background=[("active", "#66303f"), ("disabled", PANEL)],
               foreground=[("disabled", "#5f687c")])
        st.configure("TEntry", fieldbackground=EDIT, foreground=FG, insertcolor=FG,
                     bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, padding=4)
        st.configure("TCombobox", fieldbackground=EDIT, background=PANEL2, foreground=FG,
                     arrowcolor=FG, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, padding=3)
        st.map("TCombobox", fieldbackground=[("readonly", EDIT)], foreground=[("readonly", FG)],
               selectbackground=[("readonly", EDIT)], selectforeground=[("readonly", FG)])
        self.option_add("*TCombobox*Listbox.background", PANEL2)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#0d1117")
        self.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))
        st.configure("TCheckbutton", background=BG, foreground=FG, font=("Segoe UI", 9), focuscolor=BG)
        st.map("TCheckbutton", background=[("active", BG)], foreground=[("active", FG)])
        st.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=BG, bordercolor=BG,
                     arrowcolor=DIM, darkcolor=PANEL2, lightcolor=PANEL2, gripcount=0)
        st.map("Vertical.TScrollbar", background=[("active", "#343b4d")])

    def _build_ui(self) -> None:
        top = ttk.Frame(self, padding=(10, 8, 10, 4))
        top.pack(fill="x")

        # row 1 - workspace
        r1 = ttk.Frame(top)
        r1.pack(fill="x", pady=(0, 6))
        ttk.Label(r1, text="Workspace").pack(side="left", padx=(0, 8))
        self.dir_var = tk.StringVar(value=self.last_dir)
        self.dir_entry = ttk.Entry(r1, textvariable=self.dir_var, font=("Consolas", 10))
        self.dir_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(r1, text="Browse...", command=self._browse_dir).pack(side="left", padx=(6, 0))

        # row 2 - model + chat controls
        r2 = ttk.Frame(top)
        r2.pack(fill="x")
        ttk.Label(r2, text="Model").pack(side="left", padx=(0, 8))
        self.model_var = tk.StringVar(value="")
        self.model_box = ttk.Combobox(r2, textvariable=self.model_var, state="readonly", width=42,
                                      font=("Segoe UI", 9))
        self.model_box.pack(side="left")
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_pick)
        ttk.Button(r2, text="Refresh", command=lambda: self._load_models(refresh=True)).pack(side="left", padx=(6, 0))
        ttk.Button(r2, text="New chat", command=self._new_chat).pack(side="left", padx=(14, 0))
        ttk.Button(r2, text="Resume last chat", command=self._resume_last).pack(side="left", padx=(6, 0))
        self.auto_var = tk.BooleanVar(value=bool(self.prefs.get("auto_yes", False)))
        ttk.Checkbutton(r2, text="Auto-approve destructive commands",
                        variable=self.auto_var).pack(side="left", padx=(14, 0))

        # transcript
        mid = ttk.Frame(self, padding=(10, 4, 10, 0))
        mid.pack(fill="both", expand=True)
        self.log = tk.Text(mid, bg=EDIT, fg=FG, insertbackground=FG, relief="flat", wrap="word",
                           font=("Consolas", 10), padx=12, pady=10, spacing3=2, borderwidth=0,
                           highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER,
                           state="disabled")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self._setup_tags()

        # input
        inp = ttk.Frame(self, padding=(10, 8, 10, 6))
        inp.pack(fill="x")
        self.input = tk.Text(inp, height=4, bg=EDIT, fg=DIM, insertbackground=FG, relief="flat", wrap="word",
                             font=("Consolas", 10), padx=10, pady=8, borderwidth=0,
                             highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT)
        self.input.pack(fill="x")
        self._placeholder = True
        self.input.insert("1.0", "Describe a task for the agent, e.g.  fix the mobile layout of index.html and check it loads")
        self.input.bind("<KeyPress>", self._on_input_key)
        self.input.bind("<Control-Return>", lambda _e: (self._run_task(), "break")[1])

        bar = ttk.Frame(inp)
        bar.pack(fill="x", pady=(6, 0))
        ttk.Label(bar, text="Ctrl+Enter to send", style="Dim.TLabel").pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop", style="Danger.TButton", command=self._stop, state="disabled")
        self.stop_btn.pack(side="right")
        self.run_btn = ttk.Button(bar, text="Run task", style="Accent.TButton", command=self._run_task)
        self.run_btn.pack(side="right", padx=(0, 6))

        # status bar
        st = tk.Frame(self, bg=PANEL)
        st.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="Ready")
        self.status_lbl = tk.Label(st, textvariable=self.status_var, bg=PANEL, fg=DIM, anchor="w",
                                   font=("Segoe UI", 9), padx=10, pady=4)
        self.status_lbl.pack(side="left", fill="x", expand=True)
        self.link_lbl = tk.Label(st, text="", bg=PANEL, fg=ACCENT, cursor="hand2",
                                 font=("Segoe UI", 9, "underline"), padx=10)
        self.link_lbl.pack(side="right")
        self.link_lbl.bind("<Button-1>", self._open_chat)
        self.usage_lbl = tk.Label(st, text="", bg=PANEL, fg=DIM, font=("Segoe UI", 9), padx=10)
        self.usage_lbl.pack(side="right")

    def _setup_tags(self) -> None:
        self.log.tag_configure("sys", foreground=DIM, font=("Consolas", 9))
        self.log.tag_configure("user", foreground=CYAN, font=("Consolas", 10, "bold"))
        self.log.tag_configure("tool", foreground=YELLOW, font=("Consolas", 10))
        self.log.tag_configure("toolres", foreground=DIM, font=("Consolas", 9))
        self.log.tag_configure("toolerr", foreground=RED, font=("Consolas", 10))
        self.log.tag_configure("final", foreground=GREEN, font=("Consolas", 10))
        self.log.tag_configure("error", foreground=RED, font=("Consolas", 10, "bold"))
        self.log.tag_configure("ok", foreground=GREEN, font=("Consolas", 9))
        self.log.tag_configure("head", foreground=ACCENT, font=("Consolas", 9, "bold"))

    # ------------------------------------------------------------ log helpers
    def _append(self, text: str, tag: str | None = None) -> None:
        self.log.configure(state="normal")
        if tag:
            self.log.insert("end", text, tag)
        else:
            self.log.insert("end", text)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _welcome(self, new_chat: bool = False) -> None:
        self._append(("geepsick coding agent  -  new chat\n" if new_chat else
                      "geepsick coding agent  -  driven by perplexity.ai (no API key)\n"), "head")
        self._append(
            "1. Pick the workspace folder the agent may read and edit.\n"
            "2. Pick any model from the list (every chat model on your Perplexity account is there).\n"
            "3. Type a task and press Run task (or Ctrl+Enter).\n\n"
            "The next task opens a new thread in your Perplexity account; the link appears at the bottom right.\n"
            "Follow-up tasks continue the same chat. Use New chat for a fresh thread, or Resume last chat.\n"
            "If the model wants to run a destructive shell command, a confirmation dialog appears.\n\n",
            "sys",
        )

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _set_status(self, text: str, color: str = DIM) -> None:
        self.status_var.set(text)
        self.status_lbl.configure(fg=color)
        self.status_lbl.update_idletasks()

    def _update_chat(self, info: dict) -> None:
        url = info.get("url") or ""
        self.chat_url = url
        self.link_lbl.configure(text=("open chat on perplexity.ai  " if url else ""))
        u = info.get("usage") or {}
        self.usage_lbl.configure(
            text=f"model calls: {u.get('model_calls', 0)}   tool calls: {u.get('tool_calls', 0)}   ")

    def _open_chat(self, _evt=None) -> None:
        if self.chat_url:
            webbrowser.open(self.chat_url)

    # ------------------------------------------------------------ model list
    def _load_models(self, refresh: bool = False) -> None:
        try:
            data = pweb.fetch_models(force=refresh)
        except pweb.WebError as exc:
            self._set_status(f"Model list unavailable: {exc}", RED)
            return
        models = data["models"]
        # universal list: every chat model on the account, sorted by display name
        ordered = sorted(
            ((mid, info.get("label") or mid) for mid, info in models.items()),
            key=lambda x: x[1].lower(),
        )
        rows: list[tuple[str, str]] = []
        d2i: dict[str, str] = {}
        i2d: dict[str, str] = {}
        for mid, label in ordered:
            disp = f"{label}  [{mid}]"
            rows.append((disp, mid))
            d2i[disp] = mid
            i2d[mid] = disp
        self.model_rows, self.display_to_id, self.id_to_display = rows, d2i, i2d
        self.model_box["values"] = [r[0] for r in rows]
        if self.current_model in i2d:
            self.model_var.set(i2d[self.current_model])
        else:
            try:
                self.current_model = pweb.resolve_model(self.current_model)
                self.model_var.set(self.id_to_display[self.current_model])
            except pweb.WebError:
                if rows:
                    self.model_var.set(rows[0][0])
                    self.current_model = rows[0][1]
        self._set_status(f"{len(models)} chat models available", DIM)

    def _on_model_pick(self, _evt=None) -> None:
        mid = self.display_to_id.get(self.model_var.get())
        if not mid:
            return
        self.current_model = mid
        self.cfg["model"] = mid
        if self.agent is not None and isinstance(self.agent.brain, agent_mod.WebBrain):
            self.agent.brain.model = mid
        self._set_status(f"Model: {mid}", DIM)

    # ------------------------------------------------------------ input placeholder
    def _on_input_key(self, evt) -> None:
        if self._placeholder and getattr(evt, "char", "") and evt.char.isprintable():
            self._placeholder = False
            self.input.delete("1.0", "end")
            self.input.configure(fg=FG)

    def _restore_placeholder(self) -> None:
        self._placeholder = True
        self.input.configure(fg=DIM)
        self.input.delete("1.0", "end")
        self.input.insert("1.0", "Describe a task for the agent, e.g.  fix the mobile layout of index.html and check it loads")

    # ------------------------------------------------------------ buttons
    def _browse_dir(self) -> None:
        if self.busy:
            return
        start = self.dir_var.get().strip() or str(Path.cwd())
        d = filedialog.askdirectory(initialdir=start if Path(start).is_dir() else str(Path.cwd()),
                                    title="Choose the workspace folder")
        if d:
            self.dir_var.set(d)

    def _current_dir(self) -> Path:
        raw = self.dir_var.get().strip() or str(Path.cwd())
        return Path(raw).expanduser().resolve()

    def _ensure_brain(self, workspace: Path) -> agent_mod.WebBrain:
        return agent_mod.WebBrain(self.cfg, self.current_model, None)

    def _ensure_agent(self, workspace: Path) -> agent_mod.Agent:
        """Reuse the current Agent (same chat) when the folder is unchanged; else start a new chat."""
        if (self.agent is not None
                and isinstance(self.agent.brain, agent_mod.WebBrain)
                and self.agent.ws.root == workspace):
            self.agent.brain.model = self.current_model
            self.agent.auto_yes = bool(self.auto_var.get())
            return self.agent
        brain = self._ensure_brain(workspace)
        self.agent = agent_mod.Agent(self.cfg, workspace, brain, auto_yes=bool(self.auto_var.get()),
                                     on_event=self._on_agent_event, confirm=self._confirm_dialog)
        return self.agent

    def _new_chat(self) -> None:
        if self.busy:
            return
        if self.agent is not None:
            self.agent.brain.new_chat()
            self.agent.chat_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.agent.chat_path = self.agent.chats_dir / f"{self.agent.chat_id}.json"
            self.agent.task_title = ""
            self.agent.usage = {"model_calls": 0, "tool_calls": 0}
        self._update_chat({"url": "", "usage": {}})
        self._clear_log()
        self._welcome(new_chat=True)
        self._set_status("New chat ready - the next task opens a fresh thread on perplexity.ai.", DIM)

    def _resume_last(self) -> None:
        if self.busy:
            return
        rec = agent_mod.find_chat("last")
        if not rec:
            messagebox.showinfo("geepsick", "No previous agent chat was found in the chats folder.", parent=self)
            return
        thread = rec.get("thread") or {}
        if not thread:
            messagebox.showinfo("geepsick", "The last chat has no thread info to resume.", parent=self)
            return
        ws = rec.get("workspace")
        if ws and Path(ws).is_dir():
            self.dir_var.set(ws)
        model = rec.get("model") or self.current_model
        if model in self.id_to_display:
            self.current_model = model
            self.model_var.set(self.id_to_display[model])
        workspace = self._current_dir()
        brain = agent_mod.WebBrain(self.cfg, self.current_model, thread=thread)
        self.agent = agent_mod.Agent(self.cfg, workspace, brain, auto_yes=bool(self.auto_var.get()),
                                     on_event=self._on_agent_event, confirm=self._confirm_dialog)
        self.agent.chat_id = str(rec.get("id") or self.agent.chat_id)
        self.agent.chat_path = self.agent.chats_dir / f"{self.agent.chat_id}.json"
        self._update_chat({"url": rec.get("url") or pweb.thread_url(thread), "usage": {}})
        self._clear_log()
        self._append(f"geepsick coding agent  -  resumed chat {self.agent.chat_id}\n", "head")
        self._append(f"{rec.get('url') or 'no url'}\n\nType a follow-up task; it continues this thread on perplexity.ai.\n\n", "sys")
        self._set_status("Resumed chat. Type a follow-up task.", DIM)

    def _run_task(self) -> None:
        if self.busy:
            return
        task = "" if self._placeholder else self.input.get("1.0", "end").strip()
        if not task:
            self._set_status("Type a task first.", YELLOW)
            self.input.focus_set()
            return
        try:
            workspace = self._current_dir()
        except OSError as exc:
            messagebox.showerror("geepsick", f"Bad workspace path: {exc}", parent=self)
            return
        if not workspace.is_dir():
            messagebox.showerror("geepsick", f"Workspace folder does not exist:\n{workspace}", parent=self)
            return
        try:
            self.agent = self._ensure_agent(workspace)
        except (agent_mod.tb.ToolError, pweb.WebError) as exc:
            messagebox.showerror("geepsick", str(exc), parent=self)
            return
        if not self.agent.task_title:
            self.agent.task_title = task[:80]

        self._placeholder = False
        self.input.configure(fg=FG)
        self.input.delete("1.0", "end")
        self._append(f"\nYOU  {datetime.now().strftime('%H:%M:%S')}\n", "head")
        self._append(task + "\n", "user")
        self._set_busy(True)
        self._set_status("Sending to perplexity.ai ...", ACCENT)
        self._remember_prefs()
        agent = self.agent
        self.worker = threading.Thread(target=self._worker_run, args=(agent, task), daemon=True)
        self.worker.start()

    def _worker_run(self, agent: agent_mod.Agent, task: str) -> None:
        try:
            answer = agent.run(task)
            self.q.put(("done", {"answer": answer, "info": agent.chat_info()}))
        except Exception as exc:  # noqa: BLE001 - show anything that goes wrong
            self.q.put(("done", {"answer": None, "error": f"{type(exc).__name__}: {exc}",
                                 "info": agent.chat_info()}))

    def _stop(self) -> None:
        if not self.busy:
            return
        self._set_status("Stopping ...", YELLOW)
        try:
            pweb.cancel_active()
        except Exception:
            pass

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.run_btn.configure(state=state)
        self.stop_btn.configure(state=("normal" if busy else "disabled"))
        self.input.configure(state=state)
        self.model_box.configure(state=("disabled" if busy else "readonly"))

    def _confirm_dialog(self, command: str) -> bool:
        """Called from the worker thread: ask the main thread to show a dialog and wait."""
        ev = threading.Event()
        box: dict = {"ok": False}
        self.q.put(("confirm", {"command": command, "event": ev, "box": box}))
        ev.wait(600)
        return bool(box["ok"])

    # ------------------------------------------------------------ agent events (worker thread)
    def _on_agent_event(self, kind: str, payload: dict) -> None:
        self.q.put((kind, payload))

    # ------------------------------------------------------------ main-thread queue pump
    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self.after(60, self._poll)

    def _handle(self, kind: str, p: dict) -> None:
        if kind == "progress":
            if p.get("clear"):
                if self.busy:
                    self._set_status("Model finished replying - reading its answer ...", ACCENT)
            else:
                tail = " ".join(str(p.get("text") or "").split())[-90:]
                if tail:
                    self._set_status("model is replying:  " + tail, ACCENT)
        elif kind == "tool_start":
            self._append(f"[{p.get('step')}] {p.get('name')}({p.get('preview')})\n", "tool")
            self._set_status(f"running tool {p.get('name')} ...", YELLOW)
        elif kind == "tool_result":
            if p.get("error"):
                self._append("     " + " ".join(str(p.get("result") or "").split())[:220] + "\n", "toolerr")
            elif p.get("name") in ("write_file", "edit_file"):
                self._append("     " + " ".join(str(p.get("result") or "").split())[:180] + "\n", "ok")
            else:
                self._append("     ok\n", "toolres")
        elif kind == "parse_error":
            self._append("(the model sent a malformed tool block - asking it to retry: "
                          + str(p.get("error")) + ")\n", "toolerr")
        elif kind == "error":
            self._set_status(f"Error: {p.get('message')}", RED)
            self._append(f"\nERROR: {p.get('message')}\n", "error")
        elif kind == "stopped":
            self._append(f"\n{p.get('message')}\n", "toolerr")
        elif kind == "chat":
            self._update_chat(p)
        elif kind == "final":
            self._append("\nMODEL\n", "head")
            self._append(str(p.get("text") or "") + "\n", "final")
        elif kind == "confirm":
            cmd = str(p.get("command") or "")
            box = p["box"]
            ev = p["event"]
            try:
                box["ok"] = messagebox.askyesno(
                    "Confirm destructive command",
                    "The agent wants to run a potentially destructive shell command:\n\n" + cmd +
                    "\n\nAllow it?", parent=self)
            except Exception:
                box["ok"] = False
            ev.set()
        elif kind == "done":
            info = p.get("info") or {}
            self._update_chat(info)
            if p.get("error"):
                self._append(f"\nworker error: {p.get('error')}\n", "error")
                self._set_status(f"Error: {p.get('error')}", RED)
            elif p.get("answer"):
                self._set_status("Done. Type a follow-up task or click New chat.", GREEN)
            else:
                self._set_status("Stopped.", YELLOW)
                self._append("\n-- stopped --\n", "sys")
            self._set_busy(False)
            self._restore_placeholder()

    # ------------------------------------------------------------ persistence
    def _remember_prefs(self) -> None:
        try:
            self.prefs.update({
                "dir": self.dir_var.get().strip(),
                "model": self.current_model,
                "auto_yes": bool(self.auto_var.get()),
                "geometry": self.geometry(),
            })
            PREFS_PATH.write_text(json.dumps(self.prefs, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _on_close(self) -> None:
        if self.busy:
            if not messagebox.askyesno("geepsick", "A task is still running. Stop it and close?", parent=self):
                return
            pweb.cancel_active()
        self._remember_prefs()
        self.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gui.py", description="geepsick GUI")
    parser.add_argument("--dir", help="workspace folder to start with")
    parser.add_argument("--model", help="website model id or label to start with")
    args = parser.parse_args(argv)

    agent_mod.load_dotenv(HERE / ".env")
    cfg = agent_mod.load_config(HERE / "config.json")
    try:
        pweb.cookie_header()
    except pweb.WebError as exc:
        # still open the window so the message is readable, but warn clearly
        print(f"warning: {exc}", file=sys.stderr)
    prefs: dict = {}
    if PREFS_PATH.is_file():
        try:
            data = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                prefs = data
        except (OSError, ValueError):
            prefs = {}
    app = GeepsickApp(cfg, prefs, initial_dir=args.dir, initial_model=args.model)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
