# geepsick agent

A small, dependency-free coding agent for Windows/macOS/Linux (Python 3.10+ and the standard library only).
Its brain is a model on **perplexity.ai**, driven through your own signed-in session — no API key, no billing.
Every new session opens a **new chat in your Perplexity account**, so you can watch or continue it on the site.

It was built from the Perplexity project **geepsick** (the AXROSEN 3D portfolio brief, three sessions with three
different models). The extracted brief and the three resulting HTML builds are in `project/`.

## 1. One-time setup

The session cookie is already saved in `.env` (git-ignored). If you ever sign out of perplexity.ai, replace it:

1. Open perplexity.ai in Chrome, DevTools → Application → Cookies → `__Secure-next-auth.session-token` → copy the value.
2. Put it in `agent\.env` after `PPLX_SESSION=` (or set the `PPLX_SESSION` environment variable).
3. Verify:

```powershell
cd C:\Users\Lunarose\Desktop\Projects\agent
python agent.py --check
```

Requirements: `curl` on PATH (built into Windows 10+, macOS and Linux) because perplexity.ai rejects plain Python HTTP clients.

## 2. Use it

```powershell
# one task against a project folder (the folder the agent may read and edit)
python agent.py "fix the mobile layout of index.html and check it loads" --dir C:\path\to\site

# interactive mode (stays in the same Perplexity chat; /new opens a new one)
python agent.py --dir C:\path\to\site

# pick a model first
python agent.py --pick-model --dir C:\path\to\site

# see / switch models
python agent.py --list-models
python agent.py "task" --dir ... --model geminineon

# continue the previous chat (or give a chat id, a context_uuid, or a perplexity.ai URL)
python agent.py "now make the button orange" --dir ... --resume last
```

Options: `--model <id or label>`, `--pick-model`, `--list-models`, `--resume <id|last|URL>`, `--max-steps N`,
`--yes` (allow destructive shell commands without asking), `--backend web|api`, `--check`.

Interactive commands: `/model [id]`, `/list`, `/new`, `/status`, `/url`, `/help`, `/exit`.

## 3. GUI — desktop app (Tauri, recommended)

The main UI is a **Tauri 2 desktop app** in `desktop/` (Rust shell + HTML/CSS/JS front-end,
driven by the Python brain through `bridge.py`):

### Single exe (no Python needed)

`desktop\geepsick.exe` is one self-contained file: the Tauri shell embeds a PyInstaller-frozen
`geepsick_bridge.exe` and extracts it on first run. Double-click `desktop\geepsick.bat` or `geepsick.exe`.

```powershell
cd C:\Users\Lunarose\Desktop\Projects\agent\desktop
python build_exe.py          # freeze bridge (PyInstaller) -> tauri build -> desktop\geepsick.exe
python build_exe.py --bridge # only re-freeze the python bridge (resources\geepsick_bridge.exe)
```

Runtime state (chats, sessions, `gui_prefs.json`, `.env` with your cookies, `bin\`) lives in
`%LOCALAPPDATA%\geepsick` (override with `GEEPSICK_HOME`). Dev escape hatch: set `GEEPSICK_AGENT_DIR` to this
folder to run `bridge.py` with system Python instead of the embedded bridge.

### Dev build

```powershell
cd C:\Users\Lunarose\Desktop\Projects\agent\desktop
npm install
npm run build          # -> src-tauri\target\release\geepsick.exe (front-end only, no embedded bridge)
# or, during development:
npm run dev
```

Already built? Just run `desktop\geepsick.exe` (or `desktop\src-tauri\target\release\geepsick.exe` for a dev build).

### Session check & cookie popup

On startup the bridge checks both sessions live (`perplexity` and `deepseek`):

- both good → the app opens straight to Ready;
- Perplexity dead, DeepSeek good → it auto-switches to DeepSeek, shows a warning, and still opens the
  popup so you can paste a fresh Perplexity cookie or dismiss with **Continue with DeepSeek**;
- any needed session dead/missing → a popup asks for the credential with a paste field:
  Perplexity cookie (bare `__Secure-next-auth.session-token` value, full cookie header, or cookie-export JSON)
  or DeepSeek `userToken`. The value is normalized, verified live, only then saved to `.env`.
  The key button in the sidebar reopens the popup any time to switch provider or update cookies.

What's in it:

- **Sleek dark design (v6)** — layered charcoal surfaces, indigo accent, hairline borders, 18px glass
  panels, frameless titlebar with min / max / close, and a small geometric orb mark. Everything is
  vector/DOM, so it stays crisp on any DPI.
- **Three-column layout** — sidebar (models, fallback chain, workspace, chat history), chat + composer, and
  a resizable right panel with **Preview** and **Files** tabs (drag the splitter to resize).
  Both side panels **collapse smoothly**: the titlebar buttons (or `Ctrl+B` for the sidebar,
  `Ctrl+Shift+B` for the preview panel) animate them in/out; the state is remembered in localStorage.
- **Model selector with icons + search + provider switch** — a popover with two provider tabs,
  **Perplexity** | **DeepSeek**, then a search box and the model list of that provider. Each row has a
  coloured provider badge plus label and id; type to filter, Enter picks the first match, Esc closes.
  Perplexity lists every chat model on your account (125); DeepSeek lists its chat models
  (`deepseek-chat`, `deepseek-deepthink`). The provider choice is saved in `gui_prefs.json`, and each
  provider remembers its own last model.
- **Fallback chain (settings gear, Perplexity only)** — ordered list of models; when the current one fails
  (insufficient credits / BLOCKED / unavailable) the agent automatically retries the next model in the chain
  and shows a "Model fallback: A → B" note. Default: Fable 5.2 Thinking → Sonnet 5.5 → Gemini 4 Neon →
  GPT-6.2 Sol. Edit, reorder, add or remove models in the Settings modal; stored in `gui_prefs.json`.
- **Chat history sidebar** — every agent chat is saved in `chats/*.json`; the list shows title, model badge
  and time. Click a chat to reopen it and continue that exact Perplexity thread. Refresh button on the label.
- **Live preview pane** — the current workspace is served on `http://127.0.0.1:<random port>/` by the bridge
  and rendered in a WebView iframe. It opens `index.html` (or the first `.html`) automatically and **reloads
  itself after every `write_file` / `edit_file` / `fetch_url`** while the agent works. Reload button, "open in
  browser" button. A tiny script is injected into served HTML so runtime JS errors, unhandled rejections and
  `console.error` calls appear in a red bar under the preview **and are handed to the build harness as
  verification input** (the agent gets one focused fix pass for them).
- **File explorer** — tree of the workspace (skips `.git`, `node_modules`, `.geepsick`...), folders collapse,
  click a file to preview it, **drag a file into the composer** to insert its path as context.
- **Drag & drop** — drop files from Explorer/Finder onto the window: files inside the workspace keep their
  relative path; files outside are copied into `attachments/` and their new path is inserted.
- **Streaming answer bubble** — as the model replies, its text grows live in an assistant bubble with a
  blinking cursor (replaced by the rendered markdown when finished).
- **Task / Build modes** — a segmented toggle in the composer:
  - **Task** = the classic one-shot agent loop.
  - **Build** = the harness: plan → approve → milestones → verify → second-model review (see below).
  - Both modes are **intent-routed**: after the agent has done work, a question like “how do i use it” is answered
    in plain text from the project context (no tool calls), while an action like “add a dark mode toggle” runs
    tools. Routing is shared by `intent.py` (fast deterministic heuristics, with a one-word model router only
    for genuinely ambiguous messages) and works for Build follow-ups and Task follow-ups.
  - Slash shortcuts in the composer: `/build <request>`, `/task <request>`, `/continue`.
- **Build panel** — when a build runs, a pill shows `Build n/N` progress; the transcript shows a plan card
  (title, spec, milestone checklist with live status, **Reject / Approve & build** buttons). After approval
  (or on **Continue build** after a restart/rejection) the harness works through the milestones on its own.
  State persists in `.geepsick/` inside the workspace so closing the app or switching models loses nothing.
- **Done feedback** — a soft chime, taskbar flash and toast when a task or build finishes.
- **Transcript details** — markdown rendering (headings, lists, bold, inline code, code blocks with Copy),
  tool calls as amber lines with spinner → ✓/✗ result, notes for nudges / fallback switches / review findings.
- **Confirm dialog** — destructive shell commands pop a glass modal with the command; Allow once / Cancel.
- **Auto** toggle in the sidebar = auto-approve destructive commands and plan approval.
- **Open chat on perplexity.ai** (sidebar, bottom) opens the current thread in your browser.
- **New chat** clears the transcript and starts a fresh thread on perplexity.ai for the next task;
  **Resume** continues the last thread. Follow-ups without New chat stay in the same thread.
  A new chat starts from scratch: nothing is injected about the user or older projects, the default
  workspace is an empty `%LOCALAPPDATA%\geepsick\workspace` folder (never the exe's `_MEI` temp dir),
  and greetings/plain questions are answered directly without a tool call or workspace tour. The agent
  reads the workspace files with its tools only when the task calls for it.
- Persistent workspace / model / fallback chain / splitter width / panel collapse state in
  `gui_prefs.json` (+ localStorage).

### Build harness (`.geepsick/` + `build.py`)

One prompt can't reliably produce a production-grade app, so **Build** turns it into a pipeline:

1. **Plan** — a fresh chat gets the planning prompt: inspect the workspace, then call `write_plan(title, spec,
   milestones)` (3–8 milestones, each with details + a testable acceptance line). Nothing is coded yet.
2. **Approve** — the plan card waits for **Approve & build** / **Reject** (skipped when Auto is on, or when using
   `--yes`; `Continue build` never asks again).
3. For every unfinished milestone, in a **fresh chat with its own focused prompt**:
   - **checkpoint** — `git init` once (kept out of commits via `.git/info/exclude` for `.geepsick/`), commit before,
     commit after; falls back to folder copies in `.geepsick/checkpoints/` if git is missing;
   - the agent implements only that milestone with the normal tools;
   - **verify** — if the live preview reports JS errors, the same agent gets one fix message; milestone passes
     only if the agent finished and no preview errors remain; checkbox updated in `.geepsick/plan.md` + `state.json`.
4. **Review** — once all milestones are done, a **different model** (second in the fallback chain) reads the
   project and writes `.geepsick/review.md` (issues list or `NO ISSUES`). If it lists real issues, a fix milestone
   is appended and built.
5. **Done** — status, toast, chime, taskbar flash; `build.jsonl` logs every phase.
6. **Follow-ups on a finished/planned project** — routed per message: questions go to an ANSWER turn (fresh chat,
   project snapshot + recent Q&A context, no tools), change requests go to an ADJUST turn (tools, checkpointed).

Build mode lives in the desktop app (`bridge.py` command `run` with `mode: "build"` / `"continue_build"`;
`approve_plan`). The CLI (`agent.py`) is Task mode; the files in `.geepsick/` are plain markdown/JSON you can read
or edit by hand.

### Stability details

- Protocol is strict UTF-8 both ways (Rust reads raw bytes, Python reconfigures stdin/stderr and writes raw
  UTF-8 bytes) — no more bridge exit on non-cp1252 characters.
- Bridge starts a localhost preview server bound to 127.0.0.1 on a random port (no external exposure) with
  `Cache-Control: no-store` so the preview always shows fresh files.
- Build milestones are resumable: kill the app mid-build, reopen, press **Continue build**.
- **Stop** is real and immediate everywhere: Task mode (between steps, mid-stream, during uploads and shell
  commands — on Windows the whole process tree is killed), Build mode (planning, approval wait, milestones,
  review), pending confirm dialogs, and the web client (POST `/api/stop` + aborted fetch). Pending approval and
  confirm modals close when you stop. Ctrl+. is the Stop shortcut; the button reads “Stop” → “Stopping…”.
- **Pause / Resume** works in both modes (between steps in Task mode, between milestones in Build mode) and
  **Steer** injects a live note into the running Task or Build agent.

### Tkinter fallback

`python gui.py` is the old dark tkinter window (Pillow not needed for `agent.py`/`bridge.py`); the Tauri app
is the one to use. `bridge.py` speaks JSON lines on stdin/stdout: the Rust side forwards events to the webview.

### Stability

- The UI never blocks: every model/tool call runs in a worker thread; events cross threads through a queue /
  Tauri events. Stop sets a sticky cancel flag (`cancel_active()` → `Cancelled`) and kills the active `curl`
  stream or shell process, so a task ends quietly as “Stopped.” instead of an error, and a new run starts clean.
- All bridge errors are caught and shown as toasts, never crash the window.
- If the model answers in plain prose without calling any tool (the "I can't reach your folder, here is the
  code" failure), the agent **nudges** it up to `max_nudges` times with a strict reminder and only accepts a
  no-tool reply as the final answer after that. Nudging is skipped for messages routed as questions (`intent.py`)
  so short answers with a code snippet stay plain text; large code dumps still nudge only on action requests.

## 4. Models (the chooser)

The chooser lists every chat model your Perplexity account can use (125 at the time of writing), fetched live
from the site and cached in `.models_cache.json` — no special-casing, sorted by label in the GUI.
The CLI adds a short "Popular" group at the top (`--list-models`, `--pick-model`).
The default in `config.json` is `claude55sonnet` (Claude Sonnet 5.5); change it there or with `--model` / the GUI.

## 5. How the agent talks to the website chat (pre-prompt)

The website has no function calling, so the agent uses a **text tool protocol**. The first message of a new
chat is built as: thread title → system rules → tool catalogue → the user's task → a final "NOW - mandatory
first step" directive that repeats the tool-block requirement right where the model will read it last.

System rules (abridged):

- You are geepsick, an autonomous coding agent. **Your tools run directly on the user's own computer** inside the
  workspace folder; the workspace is real. Never say you cannot reach it; never tell the user to copy files.
- Inspect before editing (`list_dir` / `read_file` / `grep`), prefer `edit_file` for small changes, run the
  cheapest check after changing code, use `fetch_url` to download assets instead of asking the user.
- Never touch files outside the workspace; destructive shell commands need confirmation.
- Final answer is short: what changed, how to run/verify, what was not verified — only when the work is done.

Tool protocol rules:

1. To call a tool, your **entire reply** is one fenced block tagged `tool` with one JSON object:
   `{"name": "read_file", "arguments": {"path": "index.html"}}` — no prose, no headings, no code for the user.
2. After a tool block, stop and wait; the next message starts with `TOOL RESULT` and carries the output/ERROR.
3. A reply with NO tool block is the FINAL answer and ends the task.
4. Never say "I can't reach…" or "copy the file into…" — `write_file` / `edit_file` are the only ways files change.

Safety nets:

- **Nudge** — if the model's first answer on an action request has no tool block and looks like prose ("here is
  the code…", "I can't reach…", or a large fenced code dump), the agent replies with a strict "STOP - you replied
  without a tool block… reply with ONLY one tool block" message and lets it retry (`enforce_tools`,
  `max_nudges`). Questions never nudge.
- **Malformed blocks** — if a tool block is invalid JSON the model is told the error and retries
  (`max_parse_retries`).

Thread state (`context_uuid`, `frontend_context_uuid`, last entry id, read-write token) is kept in
`chats/<id>.json` and refreshed after every model reply, so `--resume` continues the exact conversation.

## 6. Tools the agent can call

| Tool | What it does |
| --- | --- |
| `read_file` | numbered lines; optional `start_line` / `end_line` |
| `write_file` | create or overwrite a whole file |
| `edit_file` | exact-match replace (unique by default, `replace_all` to allow many) |
| `list_dir` | list one directory |
| `find_files` | glob, e.g. `**/*.tsx` (skips `node_modules`, `.git`, ...) |
| `grep` | regex search with optional filename filter |
| `run_shell` | run a command in the workspace (PowerShell on Windows), timeout + truncated output |
| `fetch_url` | download a URL into the workspace (`path` given → saves bytes, any type up to 20 MB); without `path` returns small text responses directly |

On the website backend the model searches the web itself, so there is no separate `web_search` tool.
`fetch_url` falls back to an unverified TLS context when Python's CA store fails on a network that browsers
and curl still trust (see the comment in `tools.py`).
All file paths are confined to the workspace; a tool error goes back to the model as `ERROR: ...`.
Potentially destructive shell commands (`rm -rf`, `git push --force`, `format`, `Remove-Item -Recurse`, ...) are
refused unless you confirm them (or pass `--yes`).

## 7. Files

```
agent/
  bridge.py        JSON-lines bridge between the Tauri UI and the agent (stdin commands / stdout events)
  paths.py         resource dir (sys._MEIPASS when frozen) vs writable HOME (GEEPSICK_HOME / %LOCALAPPDATA%\geepsick)
  webchat.py       web chat server (chat-only public UI, SSE, sessions, --watch supervisor, tunnel)
  pairhub.py       loopback pairing hub for the Chrome extension (127.0.0.1:8791-8799, /ping /pair /sync /status)
  apiserver.py     optional OpenAI-compatible local API (127.0.0.1:8790, toggle in Settings)
  features.py      the 22 Settings feature toggles (defaults + normalize, persisted in gui_prefs.json options)
  checkpoints.py   per-chat file snapshots (before.bin + manifest.json) and rewind restore
  extension/       Chrome MV3 extension "geepsick session sync" (manifest, background.js, popup, icons)
  web/             web chat frontend (index.html, app.css, app.js)
  desktop/         Tauri 2 desktop app (Rust shell + HTML/CSS/JS front-end)
    build_exe.py   single-exe pipeline: freeze bridge -> tauri build -> desktop\geepsick.exe
    geepsick.bat      double-click launcher for the built exe
    geepsick.exe      the shipped single-file app (no Python install needed)
    ui/            index.html, styles.css, app.js (clean dark UI + auth cookie popup)
    src-tauri/     Cargo project: src/main.rs spawns the embedded bridge, forwards events, window controls, open_url
                   target\release\geepsick.exe   <- dev build output
  gui.py           tkinter fallback UI (python gui.py)
  agent.py         CLI, chooser, agent loop, pre-prompt, text tool protocol + nudge
  pweb.py          perplexity.ai web client (SSE ask, follow-up, model list, session check, cancel)
  dweb.py          DeepSeek web client (token + PoW via Node + SSE completion)
  ds_pow.js / ds_worker.js / ds_worker_data.js   DeepSeek's own JS proof-of-work solver, run under Node
  tools.py         workspace tools + schemas (incl. fetch_url)
  llm.py           optional API backend (OpenAI-compatible chat completions)
  config.json      defaults (backend, model, limits, enforce_tools, max_nudges)
  INSTRUCTIONS.md  reference brief from the original project (not injected into prompts any more)
  MEMORY.md        reference account notes (not injected into prompts any more)
  .env             your session cookie (private; created for you)
  .env.example     template
  project/         raw project export + sessions/*.json
    sessions/artifacts/  the three AXROSEN builds (index.html, axrosen_3d_portfolio.html, AXROSEN.html)
                       and the Python build scripts the models wrote
  chats/           one json per agent chat (model, workspace, thread ids, url)
  sessions/        run transcripts (jsonl, one per task run)
  gui_prefs.json   last workspace / model / auto-approve (shared by both GUIs)
  .models_cache.json  cached website model list
```

Building the desktop app needs Node + Rust (`rustup`, MSVC build tools) + Python with PyInstaller for the
single exe. Rebuilding after a bridge change: `python desktop\build_exe.py` (full, ~2 min); UI-only changes:
`cd desktop && npm run build` then copy `src-tauri\target\release\geepsick.exe` over `desktop\geepsick.exe` (~20 s).
`python desktop\build_exe.py --bridge` only re-freezes `src-tauri\resources\geepsick_bridge.exe`.

## 8. Config (`config.json`)

| Key | Meaning |
| --- | --- |
| `backend` | `web` (default, perplexity.ai session) or `api` (Orchestrator API key) |
| `model` | Website model id (web) — e.g. `claude55sonnet` |
| `max_steps` | Tool rounds per task before the agent stops (default 40) |
| `shell_timeout` | Seconds before a shell command is stopped (default 60) |
| `max_tool_output_chars` | Output cap returned to the model (default 12000) |
| `web_timeout` | Seconds to wait for one perplexity.ai answer (default 240) |
| `max_parse_retries` | Retries when the model sends a malformed tool block (default 3) |
| `enforce_tools` | Nudge the model when it replies in prose without calling a tool (default true) |
| `max_nudges` | How many nudges per task before accepting a no-tool reply (default 2) |
| `api.*` | Only for `--backend api`: base_url, model (`anthropic/claude-sonnet-5-5`), key env var, etc. |

## 9. Notes and limits

- The cookie is a live session credential. `.env` is git-ignored; don't share the folder. Signing out of
  perplexity.ai invalidates it — then paste a fresh token.
- Each model call is one message in the Perplexity chat, so long tasks also burn your normal website usage limits.
  The Copilot answers may include "Step 1:" style headings; that's the site's own formatting and harmless.
- The chat title in your Perplexity sidebar starts with "geepsick coding agent - <task>".
- No streaming to the terminal is shown beyond a one-line progress tail (the final answer is printed at the end).
- `run_shell` timeout kills the shell process; on Windows a stubborn child process may outlive it.
- The `api` backend still works exactly as before if you ever get an API key: `--backend api`.

## 10. DeepSeek provider (chat.deepseek.com) — wired

The desktop app can use **your own chat.deepseek.com account** instead of Perplexity:

- In the model popover pick the **DeepSeek** tab. Models: `deepseek-chat` (DeepSeek Chat) and
  `deepseek-deepthink` (DeepSeek DeepThink — `thinking_enabled`, the reasoning text is logged as `thinking`).
- **Auth:** DeepSeek's web API needs `Authorization: Bearer <token>`. The token lives in the browser at
  `localStorage["userToken"]` (JSON `{"value":"<token>","__version":...}`). Put the `value` in
  `agent/.env` as `DEEPSEEK_TOKEN=...` (or as an environment variable). Get it in DevTools -> Application ->
  Local Storage -> https://chat.deepseek.com -> `userToken`, or in the console:
  `JSON.parse(localStorage.getItem("userToken")).value`. Signing out of DeepSeek invalidates it.
- **Proof of work:** every completion needs `X-DS-PoW-Response`, solved from
  `POST /api/v0/chat/create_pow_challenge` (`DeepSeekHashV1`, difficulty 144000). That algorithm is not
  standard SHA3, so we run the site's own JS worker under Node (`ds_pow.js` + `ds_worker.js` +
  `ds_worker_data.js` in `agent/`, fetched 2026-12-23). Needs `node` on PATH; ~2-4 s per message.
- **Flow (`dweb.py`):** `create_session` -> `create_pow_challenge` -> solve (Node) -> `POST /api/v0/chat/completion`
  (SSE: `fragments` snapshots + `APPEND` deltas, THINK/RESPONSE fragment types) -> `session_id` + last
  `message_id` kept in the chat record for follow-up turns (`parent_message_id`). Multi-turn memory verified.
  If DeepSeek rejects a stored parent (`biz_code 26`, `invalid message id`), `ask()` looks up the latest
  ASSISTANT `message_id` via `/api/v0/chat/history_messages` and retries once; if the session is still
  broken it opens a fresh DeepSeek session automatically and reports the real `biz_msg` + toast text.
- **What works:** Task mode fully (tool protocol, nudges, streaming progress, chat history, resume).
  **Build mode requires the Perplexity provider** (the harness reviewer/fallback chain is Perplexity-specific);
  the bridge answers with a toast if you press Build while on DeepSeek. Fallback chain is Perplexity-only.
- **Safety:** the token lives only in the git-ignored `.env`; `dweb.py` never logs it. Stop works
  (`dweb.cancel_active()`). The probe during development was read-only + one test session, tiny prompts.
## 11. Web chat (chat-only, shareable) — webchat.py + web/

`python webchat.py` starts a small web chat that anyone with the link + access code can use.
It is **chat only**: no tools, no workspace, no files touched on this PC. The server just forwards messages
to your Perplexity / DeepSeek accounts and streams the answer back.

```powershell
cd C:\Users\Lunarose\Desktop\Projects\agent
python webchat.py --port 8742 --lan --tunnel --code <your-code>
```

- `--lan` also listens on the Wi-Fi (prints `http://<lan-ip>:<port>/?code=...`).
- `--tunnel` also exposes a public https URL:
  - if `webchat_tunnel.yml` exists (named Cloudflare tunnel `geepsick-webchat` → `https://geepsick.rosendevs.qzz.io`,
    created 2026-12-23 with the account's own cloudflared login; DNS record `geepsick.rosendevs.qzz.io` added to
    the `rosendevs.qzz.io` zone). The file hard-codes `service: http://127.0.0.1:8742` — keep the port at 8742.
  - otherwise falls back to a `trycloudflare.com` quick tunnel.
- The share link is `https://geepsick.rosendevs.qzz.io/?code=<your-code>` (the `code` query logs the visitor in and
  is stripped from the address bar). Without `--code` a random 8-character code is generated and printed.
- **Auth**: HttpOnly cookie `geepsick_code` (7 days) set by `POST /api/login {code}` or the `?code=` link. Every
  `/api/*` endpoint except `/api/login` requires it. Brute-forcing is slowed by a 0.4 s delay; messages and
  uploads are limited per IP (40 per 10 min), and only one model call runs at a time.
- **Chat only**: the page talks to `/api/chat` → `pweb.ask` (Perplexity) or `dweb.ask` (DeepSeek). No tools,
  no shell, no workspace path is ever accepted from the browser.
- **Models**: provider tabs (Perplexity | DeepSeek) + model dropdown. The default for a fresh visitor is
  **Claude Fable 5.2** (`claudefable52`); choice is remembered per browser (`localStorage`). Perplexity models are
  fetched live (125), DeepSeek offers `deepseek-chat` and `deepseek-deepthink` (thinking text shown as a
  collapsible "Thinking" block).
- **Attachments** (paperclip / paste a screenshot / drag & drop, up to 8 files, 20 MB each, images + txt, md, csv,
  json, code, pdf, doc(x), xls(x), ppt(x), zip...):
  - `POST /api/upload` (multipart, `sid`, `provider`, `file`) → stored in `%TEMP%\geepsick_webchat_uploads\`, sent to
    the provider and registered to the browser session; `/api/chat` takes `attachments: [ids]`.
  - DeepSeek: `dweb.upload_file` (PoW-protected) + waits for parsing (`SUCCESS`) before the message so
    "invalid ref file id" does not happen.
  - Perplexity: `pweb.upload_file` → `/rest/uploads/create_upload_url` → S3 presigned POST → attachment URL sent
    in the ask params (`attachments` + `fileAttachments`). **Note:** Perplexity rate-limits uploads per account
    (`rate_limited: true`) — when that happens the chip shows the error and suggests DeepSeek. The flow itself is
    verified (uploaded `hello.txt` → Fable 5.2 read "hello there" from it).
- **Rendering**: markdown (headings, lists, bold, links, inline code, code blocks with a Copy button, quotes),
  streaming text, Stop, New chat, history in `localStorage` (last 40 messages; restores attachment names),
  collapsible thinking blocks, toasts.
- **Files the model links** are clickable; code blocks have Copy. Uploaded-attachment chips show a thumbnail for
  images.
- Sessions live in memory (6 h TTL); a new tab = a new session; the server keeps the provider thread
  (`context_uuid`/`session_id`) so follow-ups remember context.

### Generated files (code-interpreter PDF / docx / xlsx / csv ... downloads)

Perplexity's code interpreter writes files and the web stream (SSE) does not carry them — they only appear in the
finished thread entry (`ASI_TOOL_INPUT` workflow items, `download_info`). So after every Perplexity answer:

1. `pweb.list_artifacts(context_uuid)` fetches `GET /rest/thread/<context_uuid>`, reads the last entry and collects
   every `download_info` url (name, size, asset_type, asset uuid) — returned as `files` on the `done` event.
2. The chat UI renders a **file card** under the answer (icon, filename, type · size, download button).
3. The card links to `GET /api/file?url=...&name=...&asset_id=...` on the webchat server (same auth cookie).
   The server calls `pweb.sign_artifact()` → `POST /rest/deeper-research/download-asset {url, filename, asset_id}`
   → gets a temporary signed S3 URL (valid 600 s; plain URLs 403), streams the bytes back with
   `Content-Disposition: attachment; filename="…"` (only `*.s3.amazonaws.com` URLs are accepted).
4. File cards are saved in the browser history (localStorage) alongside the message, so they survive a reload —
   each click re-signs a fresh URL.

### Built-in file viewer (PDF / image / text / media)

Clicking a generated file card opens a viewer modal instead of downloading:
- **PDF** — fetched inline (`/api/file?...&inline=1`) and shown in an embedded browser PDF frame; buttons: zoom
  n/a, **Open in tab**, **Download**, close (Esc / backdrop click).
- **Image** (png/jpg/gif/webp/svg/bmp …) — fitted to the modal; click image or `+` / `−` / `0` keys to zoom
  (0.5×–4×, scrolls when larger than the window).
- **Text / code** (txt, md, csv, json, xml, yaml, py, js, ts, html, css, sql …) — monospace `<pre>`.
- **Audio / video** (mp3, wav, ogg, mp4, webm …) — `<audio>` / `<video>` players.
- Anything else → "Preview not available" with a Download button.
- Uploaded image chips in your own messages open in the same viewer (local preview, no round-trip).
- `/api/file` now takes `inline=1` (disposition `inline`, otherwise `attachment`), sets a proper Content-Type,
  and caches fetched bytes for 5 minutes per URL (`FILE_CACHE`) so reopening a file is instant.
- Generated-file listing skips the interpreter's placeholder "file" asset (size 0, no extension).

### Hot reload ("upgrade without restarting the server")

`python webchat.py ... --watch` starts a tiny supervisor:
- the **cloudflared tunnel stays up in the parent process** — it is not touched on reloads;
- a **child** process runs the actual server; when any of `webchat.py`, `pweb.py`, `dweb.py`, `agent.py` or any file
  in `web/` changes, the parent restarts the child (≈1 s) and logs `watcher: change detected — reloading server`;
- **sessions are persisted** to `webchat_sessions.json` (thread ids, model, attachments; git-ignored, 6 h TTL) and
  reloaded at startup, so follow-up messages keep their conversation context across reloads;
- **the browser notices**: the page polls `/api/version` every 4 s (a fingerprint of web files + server code) and
  shows a **"↻ New version — reload"** pill when it changes. Static files are served from disk with `no-store`,
  so a normal refresh is always enough for UI changes.
- `web/` now serves any allow-listed static file (html, css, js, svg, png, woff2, json…), not only the three originals.

Start: `python webchat.py --port 8742 --lan --tunnel --code <code> --watch`

## 12. Browser extension — live session sync (`extension/` + `pairhub.py`)

The Chrome extension **geepsick session sync** pairs with the running `geepsick.exe` and pushes fresh cookies the
moment you log in — no more copy/pasting into the popup.

### How the pair works

1. `bridge.py` starts `pairhub.py` on a loopback port in `127.0.0.1:8791–8799` (first free one).
2. The extension's service worker probes `/ping` across that range until it finds `{"app":"geepsick"}`.
3. Pairing: `POST /pair` — the hub only answers when the request `Origin` is `chrome-extension://…`, and
   returns the per-install token (persisted in `%LOCALAPPDATA%\geepsick\pair.json` and in `chrome.storage.local`).
4. Capture:
   - **Perplexity** — `chrome.cookies.getAll({domain:"perplexity.ai"})` → `__Secure-next-auth.session-token`
     (single cookie, or `.0`/`.1` chunks concatenated in order).
   - **DeepSeek** — `chrome.scripting.executeScript` in any open `chat.deepseek.com` tab reads
     `localStorage["userToken"]` and takes its `.value`.
5. Push: `POST /sync` with `X-Geepsick-Token` and `{"perplexity": "...", "deepseek": "...", "trigger": "..."}`.
   The bridge live-verifies each token (`check_provider_auth`), writes `.env` only on success, updates the
   cached auth state, and emits `auth_sync` + `auth` events so the desktop session rows/dot update live.
6. `/status` returns paired flag + last sync results; the popup shows them.

Sync triggers: `cookies.onChanged` (Perplexity), `tabs.onUpdated` (both sites), `onInstalled`/`onStartup`,
a 1-minute `chrome.alarms` tick, and the popup's **Sync now** button. Payloads are hashed (FNV-1a) so an
unchanged session isn't re-verified every minute; a changed cookie or a forced sync goes through.

### Install (unpacked)

1. `chrome://extensions` → enable **Developer mode** → **Load unpacked** → pick `extension/`.
2. Launch `geepsick.exe`; log in on perplexity.ai / chat.deepseek.com in Chrome.
3. Toolbar icon → the pill shows `paired · :8791`; session rows show live/rejected. The desktop auth modal
   gets a **Browser sync** row showing the last sync.

### Endpoints

| route | auth | purpose |
|---|---|---|
| `GET /ping` | none | discovery (`{"app":"geepsick","ok":true,"port":N}`) |
| `POST /pair` | `Origin: chrome-extension://…` only | returns `{token, port}` |
| `POST /sync` | `X-Geepsick-Token` | `{perplexity?, deepseek?, trigger?}` → `{results, at}` |
| `GET /status` | `X-Geepsick-Token` | `{port, paired, last_sync}` |

Bodies are capped at 64 KiB, token compare is `hmac.compare_digest`, and the hub binds loopback only.

## 13. Local OpenAI-compatible API (`apiserver.py`, toggle in Settings)

Flip **Settings → Local API → Enable local API endpoint** to serve geepsick's own models on
`http://127.0.0.1:8790/v1` (port editable, default 8790; persisted in prefs with a 48-hex API key).
Any OpenAI Chat Completions client — opencode, kilocode, Cursor, Continue, Aider, curl — can then use
`claudefable52`, `deepseek-chat`, etc. as ordinary models, no extra keys, billed to your own sessions.

### Endpoints

| route | auth | notes |
|---|---|---|
| `GET /v1/health` | none | `{"ok":true,"app":"geepsick"}` |
| `GET /v1/models` | Bearer key | current model first, then Perplexity ids, DeepSeek ids, `auto` |
| `GET /v1/models/<id>` | Bearer key | one model object |
| `POST /v1/chat/completions` | Bearer key | `stream: true/false`; `messages` any role sequence |
| `GET /v1/sessions` | Bearer key | chat list (pinned first); needs the **Remote session API** toggle on |
| `GET /v1/events?since=N` | Bearer key | ring buffer of protocol events after seq `N` |
| `POST /v1/sessions/<id>/resume` | Bearer key | resume a saved chat as the live one |
| `POST /v1/sessions/<id>/task` | Bearer key | resume that chat and run `{"task": "..."}` |
| `POST /v1/tasks` | Bearer key | start a task in the open chat (`{"task": "...", "dir": "...", "auto_yes": false}`) |

### Client config (opencode / kilocode / generic)

```
baseURL: http://127.0.0.1:8790/v1
apiKey:  <the key shown in Settings → Local API>
model:   claudefable52   (or deepseek-chat, deepseek-deepthink, auto, …)
```

- Routing: `deepseek*` ids and `deepseek/<id>` go to DeepSeek; `perplexity/<id>` / `auto` / ids go to
  Perplexity (`pweb.resolve_model` handles labels and unique prefixes). Unknown model → 400 with the
  resolver's message.
- Stateless: the whole `messages` array is flattened into one prompt per call (single user turn stays
  plain; multi-turn becomes a `[system]/[user]/[assistant]` transcript with a final instruction).
  Streaming diffs the cumulative provider snapshots into OpenAI `chat.completion.chunk` deltas and ends
  with `data: [DONE]`.
- Toggle applies instantly (`cmd: toggle_api`), no app restart; `regen_api_key` rotates the key and
  restarts the listener. Port busy → `api.error` surfaced in the modal, nothing crashes.
- Bound to `127.0.0.1` only; one request at a time (web clients share a single cancel slot); client
  disconnect cancels the upstream call. No tool-calling — pure chat text.

## 14. Power features (all toggleable in Settings)

Every feature below is a switch under **Settings → Features — toggle anything** (22 switches, plus
Enable all / Disable all, and each one is also a command-palette action). Toggles persist in
`gui_prefs.json` → `options` and apply live to the open agent:

| toggle | what it does |
|---|---|
| Checkpoints & rewind | Snapshot every `write_file`/`edit_file` target into `<HOME>/checkpoints/<chat>/<seq>/before.bin` + `manifest.json`; each assistant answer gets a **↺ Rewind here** button that trims the chat to that point and restores/deletes every file changed after it (newest first, path-escape guarded). Off = no snapshots and rewind is refused. |
| Diff previews | Capture a `+/-` unified diff for every write/edit, shown under the tool call and stored in the chat record (`diff`). |
| .geepsickignore guard | Default safety list (`.env`, `*.env`, `*.pem`, `*.key`, lockfiles, `node_modules`, `.git`, `.venv`, …) plus patterns in `<workspace>/.geepsickignore`; modifying a matched path needs confirmation (auto-approve or a confirm dialog) or is refused. |
| Rate-limit backoff & retries | Retries throttled Perplexity uploads/asks with backoff and caches DeepSeek PoW challenges until just before expiry. |
| Provider health & auto-fallback | Titlebar dots (click to re-check both sessions live); when a run dies on an auth-style error the other provider is verified and auto-selected. |
| History sync | Rebuild the open chat's transcript from the provider's own thread history (`POST`-like `sync_history` command). |
| Chat & message search | Sidebar search across every chat's title, prompts, answers, tool names/previews/results, with snippets, hit focus and optional provider/model/workspace filters. |
| Export (Markdown / JSON) | Writes the open chat to `<chat workspace>/exports/<chat_id>.md|json`. |
| Share links | Saves a read-only copy served at `http://127.0.0.1:<preview port>/__share/<token>` and copies the link. |
| Account profiles | `profiles/<name>.env` cookie sets; save the current sessions, switch accounts without re-pasting (sessions re-verified live; values are never shown). |
| Live steering | Type in the composer while a task runs; the note is injected at the agent's next step (`USER STEERING`), capped at 8 per task. |
| File attachments | Dropped/imported files are attached as chips and uploaded to the provider (Perplexity S3 upload or DeepSeek file upload) with the next task. |
| Session plan panel | Sidebar list of prompts, tool steps (running/ok/error) and touched files for the current chat, persisted across resume. |
| Remote session API | Enables the `/v1/sessions`, `/v1/tasks`, `/v1/events` routes on the local API. |
| Browser extension tools | Settings box with pairing status, **Request sync now**, and the last sync result per provider. |
| Command palette | Ctrl+K launcher for chats, model/provider, pause/stop, export/share/sync, chat org, and every feature toggle. |
| Message timestamps | Relative times under messages plus date separators (stored `ts` values survive resume). |
| Icon rail | When the sidebar is collapsed keep a 54 px quick-action rail instead of hiding it. |
| Retry failed tool calls | One-click ↻ Retry under any failed tool result (re-dispatches the same tool + arguments and records a new checkpoint/diff). |
| Token usage estimate | Approximate ~tokens counter in the sidebar stats (`chars // 4`, persisted per chat). |
| Pin / rename / archive chats | Sidebar row actions with pinned-first grouping, an archived section toggle and rename modal (survives resume/save). |
| Save generated files to workspace | File cards from model-generated artifacts get a **Save to workspace** button that downloads to the workspace root (unique names, never overwrites). |

Chat organisation extras: pause/resume between steps (`paused` event) and Stop (also exits while paused).
All chat-scoped commands (`rewind`, `export_chat`, `share_chat`, `sync_history`, `checkpoints_list`)
accept an explicit `chat_id` from the UI, so they always act on the chat on screen — never a
different, newer file. Checkpoints live in the writable HOME, not the workspace; deleting the chat
folder or turning the feature off leaves them untouched on disk.
