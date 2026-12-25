/* geepsick desktop UI (v2) — chat + live preview + files + build harness */
const TAURI = window.__TAURI__ || {};
const invoke = TAURI.core ? TAURI.core.invoke : async () => {};
const listen = TAURI.event ? TAURI.event.listen : async () => {};
const getWin = TAURI.window ? TAURI.window.getCurrentWindow : () => null;

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

const state = {
  provider: "perplexity",
  models: [],
  model: "",
  fallback: [],
  dir: "",
  autoYes: false,
  busy: false,
  chatUrl: "",
  chatId: "",
  user: "",
  pickerOpen: false,
  initDone: false,
  pendingConfirm: null,
  chats: [],
  tree: null,
  collapsed: new Set(),
  previewPort: 0,
  previewPath: "",
  previewErrors: [],
  rightTab: "preview",
  selFile: "",
  mode: "task",
  build: null,
  awaitingApproval: false,
  planEl: null,
  streamEl: null,
  approvalBusy: false,
  settingsDraft: null,
  auth: {
    perplexity: { ok: false, user: "", error: "", checked: false },
    deepseek: { ok: false, user: "", error: "", checked: false },
  },
  authMode: "perplexity",
  authError: "",
  authBusy: false,
  authOpen: false,
  authManual: false,
  ext: { paired: false, port: 0, last_sync: null, sync_requested: 0 },
  api: { enabled: false, want: false, port: 8790, key: "", base_url: "", error: "" },
  options: {},
  paused: false,
  attachments: [],
  transcript: [],
  chatQuery: "",
  searchResults: null,
  searchTimer: null,
  showArchived: false,
  profiles: [],
  profilesActive: "default",
  paletteOpen: false,
  paletteItems: [],
  paletteIdx: 0,
  renameId: "",
  renameOpen: false,
};

/* ------------------------------------------------------------------ helpers */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function short(s, n) {
  const t = String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  return t.length <= n ? t : t.slice(0, n - 1) + "…";
}
function nowTime() { return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }); }
function fmtBytes(n) {
  if (n == null) return "";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}
function fmtWhen(s) {
  if (!s) return "";
  const d = new Date(s);
  if (isNaN(d.getTime())) return "";
  const same = d.toDateString() === new Date().toDateString();
  return same ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : d.toLocaleDateString([], { month: "short", day: "numeric" });
}
function baseName(p) {
  const s = String(p || "").replace(/[\\/]+$/, "");
  const i = Math.max(s.lastIndexOf("/"), s.lastIndexOf("\\"));
  return i >= 0 ? s.slice(i + 1) : s;
}
function fmtCount(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e4) return (n / 1e3).toFixed(1) + "k";
  return String(Math.round(n));
}
function relTime(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  if (isNaN(d.getTime())) return "";
  const diff = Math.max(0, Date.now() - d.getTime());
  const m = Math.floor(diff / 60000);
  if (m < 1) return "just now";
  if (m < 60) return m + "m ago";
  const h = Math.floor(m / 60);
  if (h < 24) return h + "h ago";
  const days = Math.floor(h / 24);
  if (days < 7) return days + "d ago";
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
}
function dateKey(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  return isNaN(d.getTime()) ? "" : d.toDateString();
}
function dateLabel(ts) {
  const d = new Date(ts);
  if (isNaN(d.getTime())) return "";
  const today = new Date();
  const y = new Date();
  y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  const opts = { weekday: "short", month: "short", day: "numeric" };
  if (d.getFullYear() !== today.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString([], opts);
}

const PROVIDERS = {
  ANTHROPIC: ["linear-gradient(135deg,#e58d6d,#c9613f)", "A"],
  OPENAI: ["linear-gradient(135deg,#1fc7a0,#0b8f6d)", "O"],
  GOOGLE: ["linear-gradient(135deg,#63a3ff,#2f6fe4)", "G"],
  XAI: ["linear-gradient(135deg,#4a5163,#14171d)", "X"],
  PERPLEXITY: ["linear-gradient(135deg,#2cc9dd,#118ea8)", "P"],
  DEEPSEEK: ["linear-gradient(135deg,#7a90ff,#3f55e0)", "D"],
  MOONSHOT_AI: ["linear-gradient(135deg,#a78bfa,#6d4aff)", "K"],
  ZAI: ["linear-gradient(135deg,#9a7dff,#5b3fe0)", "Z"],
  FIREWORKS: ["linear-gradient(135deg,#ffa14a,#f06a1f)", "F"],
  AMAZON: ["linear-gradient(135deg,#ffb547,#e08a00)", "a"],
  META: ["linear-gradient(135deg,#3b82f6,#1d4ed8)", "M"],
  MISTRAL: ["linear-gradient(135deg,#ff8a3d,#f2540f)", "M"],
  NVIDIA: ["linear-gradient(135deg,#9bd41a,#5f9500)", "N"],
  COHERE: ["linear-gradient(135deg,#4fd8cf,#1f9e98)", "C"],
  OTHER: ["linear-gradient(135deg,#6a7694,#434c66)", "•"],
};
function provMeta(p) {
  const k = String(p || "").toUpperCase();
  if (PROVIDERS[k]) return { bg: PROVIDERS[k][0], ch: PROVIDERS[k][1] };
  return { bg: "linear-gradient(135deg,#6a7694,#434c66)", ch: k ? k[0] : "•" };
}
function badgeHtml(provider) {
  const m = provMeta(provider);
  return `<span class="ico-badge" style="background:${m.bg}">${esc(m.ch)}</span>`;
}
function paintBadge(el, provider) {
  if (!el) return;
  const m = provMeta(provider);
  el.style.background = m.bg;
  el.textContent = m.ch;
}
function modelById(id) { return state.models.find((m) => m.id === id) || null; }
function modelLabel(id) { const m = modelById(id); return m ? m.label : (id || "?"); }
function providerLabel(p) { return p === "deepseek" ? "DeepSeek" : "Perplexity"; }
function providerHost(p) { return p === "deepseek" ? "chat.deepseek.com" : "perplexity.ai"; }
function updateProviderUI() {
  const p = state.provider === "deepseek" ? "deepseek" : "perplexity";
  $$("#provider-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.provider === p));
  const chip = $(".tb-chip");
  if (chip) chip.textContent = providerHost(p);
  const fb = $("#fallback-btn");
  if (fb) fb.classList.toggle("hidden", p !== "perplexity");
}

function send(obj) {
  try { invoke("backend_send", { msg: JSON.stringify(obj) }); } catch (e) { console.error(e); }
}

/* ------------------------------------------------------------------ feature toggles */
const OPTION_DEFS = [
  ["checkpoints", "Checkpoints & rewind", "Snapshot files before every write/edit; rewind any answer to undo later changes and trim the chat."],
  ["diffs", "Diff previews", "Show a +/- diff under every write_file and edit_file call."],
  ["ignore", ".geepsickignore guard", "Respect .geepsickignore rules and ask before touching ignored paths."],
  ["backoff", "Rate-limit backoff & retries", "Retry uploads and PoW challenges with backoff when a provider throttles."],
  ["health", "Provider health & auto-fallback", "Titlebar health dots re-check both sessions; auto-switch provider if one signs out mid-task."],
  ["sync_history", "History sync", "Rebuild this chat's transcript from the provider's own thread history."],
  ["search", "Chat & message search", "Search titles, prompts, answers and tool output across every chat."],
  ["export", "Export (Markdown / JSON)", "Write the current chat to workspace/exports/."],
  ["share", "Share links", "Serve a read-only copy of the chat from the local preview server."],
  ["profiles", "Account profiles", "Keep several cookie sets and switch accounts without re-pasting."],
  ["steer", "Live steering", "Type while the agent is running to inject guidance at its next step."],
  ["attachments", "File attachments", "Upload dropped files to the provider together with the task."],
  ["plan_panel", "Session plan panel", "Sidebar list of steps, tool calls and touched files for the current chat."],
  ["api_sessions", "Remote session API", "The local API also lists sessions, accepts tasks and streams events."],
  ["ext_sync", "Browser extension tools", "Request a sync from the extension and show its status in Settings."],
  ["palette", "Command palette", "Ctrl+K launcher for every action."],
  ["timestamps", "Message timestamps", "Relative times and date separators in the transcript."],
  ["icon_rail", "Icon rail when sidebar is collapsed", "Keep a slim quick-action rail instead of hiding the sidebar fully."],
  ["retry_tool", "Retry failed tool calls", "One-click retry button under a failed tool result."],
  ["usage", "Token usage estimate", "Approximate token counter in the sidebar stats."],
  ["chat_org", "Pin / rename / archive chats", "Organise the sidebar chat list."],
  ["send_to_workspace", "Save generated files to workspace", "Download files the model generates (PDF, CSV, …) straight into the workspace."],
];
const OPTION_MAP = Object.fromEntries(OPTION_DEFS.map((d) => [d[0], d]));
function opt(key) { return state.options[key] !== false; }

function applyOptionsUI() {
  const app = $("#app");
  if (!app) return;
  for (const d of OPTION_DEFS) app.classList.toggle("feat-" + d[0], opt(d[0]));
  for (const key of Object.keys(state.options || {})) {
    if (!OPTION_MAP[key]) app.classList.toggle("feat-" + key, !!state.options[key]);
  }
  if (!opt("search") && state.searchResults !== null) {
    state.searchResults = null;
    state.chatQuery = "";
    const inp = $("#chat-search");
    if (inp) inp.value = "";
    const clr = $("#chat-search-clear");
    if (clr) clr.classList.add("hidden");
  }
  syncRail();
  renderOptionsList();
  renderChats();
  renderProfiles();
  renderExtSettings();
  updateHealth();
  updateSidePlan();
  updatePauseUI();
}

function setOptions(patch) {
  Object.assign(state.options, patch);
  applyOptionsUI();
  send({ cmd: "set_options", options: patch });
}

function renderOptionsList() {
  const wrap = $("#options-list");
  if (!wrap) return;
  if (!wrap.children.length) {
    const frag = document.createDocumentFragment();
    for (const [key, label, desc] of OPTION_DEFS) {
      const row = document.createElement("label");
      row.className = "opt-row";
      row.title = desc;
      row.innerHTML =
        `<input type="checkbox" class="hidden-chk opt-chk" data-opt="${key}" />` +
        `<span class="switch"><span class="knob"></span></span>` +
        `<span class="opt-text"><b>${esc(label)}</b><em>${esc(desc)}</em></span>`;
      frag.appendChild(row);
    }
    wrap.appendChild(frag);
  }
  wrap.querySelectorAll(".opt-chk").forEach((chk) => { chk.checked = opt(chk.dataset.opt); });
}

function updateHealth() {
  for (const [prov, sel] of [["perplexity", "#h-dot-pplx"], ["deepseek", "#h-dot-ds"]]) {
    const el = $(sel);
    if (!el) continue;
    const a = state.auth[prov] || {};
    const cls = a.checked === false ? "wait" : (a.ok ? "ok" : "bad");
    el.className = "h-dot " + cls;
    el.title = `${providerLabel(prov)}: ${a.checked === false ? "checking…" : (a.ok ? "connected" + (a.user ? " · " + a.user : "") : (a.error || "not connected"))} — click to re-check`;
  }
}
function requestHealth() {
  for (const prov of ["perplexity", "deepseek"]) {
    if (state.auth[prov]) state.auth[prov].checked = false;
  }
  updateHealth();
  send({ cmd: "health" });
}

function renderProfiles() {
  const wrap = $("#profiles-list");
  if (!wrap) return;
  const list = state.profiles || [];
  wrap.innerHTML = "";
  for (const p of list) {
    const row = document.createElement("div");
    row.className = "profile-row" + (p.active ? " active" : "");
    const canUse = !p.active;
    row.innerHTML =
      `<span class="pr-name">${esc(p.label || p.name)}</span>` +
      `<span class="pr-badges">` +
      `<span class="pr-b ${p.perplexity ? "ok" : ""}" title="Perplexity session ${p.perplexity ? "saved" : "missing"}">P</span>` +
      `<span class="pr-b ${p.deepseek ? "ok" : ""}" title="DeepSeek session ${p.deepseek ? "saved" : "missing"}">D</span>` +
      `</span>` +
      `<button class="btn ghost small pr-use" ${canUse ? "" : "disabled"}>${p.active ? "Active" : "Use"}</button>`;
    const btn = row.querySelector(".pr-use");
    if (btn && canUse) btn.addEventListener("click", () => {
      if (state.busy) { toast("warn", "A task is still running. Stop it first."); return; }
      send({ cmd: "switch_profile", name: p.name });
    });
    wrap.appendChild(row);
  }
}

function saveProfile() {
  const inp = $("#profile-name");
  const name = inp.value.trim();
  if (!name) { toast("warn", "Give the profile a name first."); inp.focus(); return; }
  if (/^default$/i.test(name)) { toast("warn", "Pick a name other than 'default'."); return; }
  send({ cmd: "save_profile", name });
  inp.value = "";
}

function renderExtSettings() {
  const st = $("#settings-ext-status");
  if (!st) return;
  const ext = state.ext || {};
  const ls = ext.last_sync;
  if (ls && ls.results) {
    const parts = [];
    for (const p of ["perplexity", "deepseek"]) {
      const r = ls.results[p];
      if (r) parts.push(`${providerLabel(p)} ${r.ok ? "✓" : "✗"}`);
    }
    const when = fmtWhen(new Date((ls.at || 0) * 1000).toISOString());
    st.textContent = `Last sync ${when || ""}${ls.trigger ? " (" + ls.trigger + ")" : ""}: ${parts.join(" · ")}.`;
    st.className = "api-hint " + (Object.values(ls.results).some((r) => r && r.ok) ? "ok" : "err");
  } else if (ext.paired) {
    st.textContent = `Paired on 127.0.0.1:${ext.port || "?"} — waiting for the extension to push a session.`;
    st.className = "api-hint ok";
  } else {
    st.textContent = ext.port ? "Not paired yet — open the extension popup or visit perplexity.ai / chat.deepseek.com to pair." : "Extension bridge offline.";
    st.className = "api-hint";
  }
}

/* ------------------------------------------------------------------ toasts */
function toast(kind, message, ms) {
  const wrap = $("#toasts");
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.textContent = message;
  wrap.appendChild(el);
  const life = ms || (kind === "error" ? 6500 : 3600);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 280); }, life);
}

/* ------------------------------------------------------------------ sound + taskbar flash */
function playDoneSound(ok) {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    const ctx = new AC();
    const notes = ok ? [659.25, 880, 1174.66] : [440, 349.23];
    notes.forEach((f, i) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.type = "sine";
      o.frequency.value = f;
      const t = ctx.currentTime + i * 0.11;
      g.gain.setValueAtTime(0, t);
      g.gain.linearRampToValueAtTime(0.075, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.5);
      o.connect(g); g.connect(ctx.destination);
      o.start(t); o.stop(t + 0.55);
    });
    setTimeout(() => { try { ctx.close(); } catch (_) {} }, 1600);
  } catch (_) {}
}
function flashTaskbar() {
  try {
    const w = getWin();
    if (w && w.requestUserAttention) w.requestUserAttention(1);
  } catch (_) {}
}
function notifyDone(ok) {
  playDoneSound(ok);
  flashTaskbar();
}

/* ------------------------------------------------------------------ status */
function setStatus(text, mode) {
  const dot = $("#status-dot");
  const st = $("#status-text");
  st.textContent = text;
  st.classList.toggle("strong", mode === "working");
  dot.className = "dot " + (mode || "");
}
function setBusy(b) {
  state.busy = b;
  $("#btn-run").disabled = b;
  $("#btn-stop").disabled = !b;
  const sl = $("#stop-label");
  if (sl) sl.textContent = "Stop";
  const pauseBtn = $("#btn-pause");
  if (pauseBtn) pauseBtn.disabled = !b;
  $("#btn-new").disabled = b;
  $("#btn-resume").disabled = b;
  $("#model-btn").disabled = b;
  $("#chk-auto").disabled = b;
  $$("#mode-seg .seg-btn").forEach((x) => { x.disabled = b; });
  if (!b) {
    state.paused = false;
    state.awaitingApproval = false;
    state.approvalBusy = false;
    renderPlanActions();
    const t = $("#status-text").textContent;
    if (t.startsWith("Sending") || t.startsWith("Model") || t.startsWith("Reading") || t.startsWith("Running")) {
      setStatus("Ready", "idle");
    }
  }
  updatePauseUI();
  updateSidePlan();
}
function updatePauseUI() {
  const btn = $("#btn-pause");
  if (!btn) return;
  const paused = !!state.paused && !!state.busy;
  btn.disabled = !state.busy;
  btn.classList.toggle("active", paused);
  const lbl = $("#pause-label");
  if (lbl) lbl.textContent = paused ? "Resume" : "Pause";
  btn.title = paused ? "Resume the agent" : "Pause the agent between steps (click again to resume)";
}

/* ------------------------------------------------------------------ model chooser */
function updateModelUI() {
  const m = modelById(state.model);
  const label = m ? m.label : (state.model || "Select a model");
  const prov = m ? (m.provider || "") : "";
  paintBadge($("#model-icon"), prov);
  $("#model-label").textContent = label;
  $("#model-provider").textContent = prov ? prov.toLowerCase() + "  ·  " + state.model : state.model;
  const chip = $("#chat-model-chip");
  if (state.model) { chip.textContent = label; chip.classList.remove("hidden"); } else { chip.classList.add("hidden"); }
  renderFallbackText();
  renderPlanActions();
}

function renderFallbackText() {
  const el = $("#fallback-text");
  if (!state.fallback.length) { el.textContent = "none — click to add"; return; }
  el.textContent = state.fallback.map((id) => modelLabel(id)).join("  →  ");
}

function renderModelList(filter) {
  const list = $("#model-list");
  const q = String(filter || "").trim().toLowerCase();
  const items = state.models.filter((m) => !q || m.label.toLowerCase().includes(q) || m.id.toLowerCase().includes(q) || (m.provider || "").toLowerCase().includes(q));
  $("#model-count").textContent = `${items.length} of ${state.models.length} chat models`;
  list.innerHTML = "";
  if (!items.length) {
    list.innerHTML = `<div class="model-empty">${state.models.length ? "No models match that search" : "No models loaded — tap Refresh list"}</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  for (const m of items) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "model-row" + (m.id === state.model ? " active" : "");
    row.setAttribute("role", "option");
    row.innerHTML =
      badgeHtml(m.provider) +
      `<span class="mr-text"><span class="mr-label">${esc(m.label)}</span><span class="mr-id">${esc(m.provider || "other")} · ${esc(m.id)}</span></span>` +
      `<svg class="mr-check" viewBox="0 0 16 16"><path d="M3.2 8.6l3.1 3.1 6.5-7.4"/></svg>`;
    row.addEventListener("click", () => selectModel(m.id));
    frag.appendChild(row);
  }
  list.appendChild(frag);
}
function positionPicker() {
  // fixed-position popover: the sidebar clips overflow, so place it against the viewport
  const pop = $("#model-pop");
  const btn = $("#model-btn").getBoundingClientRect();
  const w = Math.min(340, window.innerWidth - 16);
  pop.style.width = w + "px";
  pop.style.left = Math.min(Math.max(8, btn.left), Math.max(8, window.innerWidth - w - 8)) + "px";
  const top = Math.round(btn.bottom + 6);
  pop.style.top = top + "px";
  const room = window.innerHeight - top - 12;
  $("#model-list").style.maxHeight = Math.max(120, Math.min(290, room - 108)) + "px";
}
function openPicker() {
  if (state.busy) return;
  const layout = $(".layout");
  if (layout && layout.classList.contains("side-collapsed")) {
    togglePanel("left");
    setTimeout(openPicker, 380);
    return;
  }
  if (!state.models.length) { send({ cmd: "list_models", refresh: true }); toast("warn", "Models are still loading…"); return; }
  state.pickerOpen = true;
  positionPicker();
  $("#model-pop").classList.remove("hidden");
  $("#model-btn").setAttribute("aria-expanded", "true");
  $("#model-search").value = "";
  updateProviderUI();
  renderModelList("");
  setTimeout(() => $("#model-search").focus({ preventScroll: true }), 30);
}
function closePicker() {
  state.pickerOpen = false;
  $("#model-pop").classList.add("hidden");
  $("#model-btn").setAttribute("aria-expanded", "false");
}
function selectModel(id) {
  if (!id) return;
  closePicker();
  // the bridge validates + resolves the id and answers with ev:"model" (or a toast if it belongs to another provider),
  // so the sidebar only changes once the backend has accepted it.
  send({ cmd: "set_model", model: id });
}

/* ------------------------------------------------------------------ fallback settings modal */
function openSettings() {
  state.settingsDraft = state.fallback.slice();
  renderFallbackList();
  renderApi();
  renderOptionsList();
  renderProfiles();
  renderExtSettings();
  send({ cmd: "list_profiles" });
  $("#fallback-add-input").value = "";
  $("#settings-modal").classList.remove("hidden");
}
function closeSettings() { $("#settings-modal").classList.add("hidden"); state.settingsDraft = null; }
function setApiState(a) {
  if (!a || typeof a !== "object") return;
  state.api = {
    enabled: !!a.enabled, want: !!a.want, port: Number(a.port || 8790),
    key: String(a.key || ""), base_url: String(a.base_url || ""), error: String(a.error || ""),
  };
  renderApi();
}
function renderApi() {
  const a = state.api;
  const chk = $("#api-enabled");
  if (!chk) return;
  chk.checked = !!a.want;
  const port = $("#api-port");
  if (document.activeElement !== port) port.value = a.port || 8790;
  $("#api-base").textContent = a.base_url || `http://127.0.0.1:${a.port}/v1`;
  $("#api-key").textContent = a.key ? a.key : "—";
  const st = $("#api-status");
  if (a.error) { st.textContent = a.error; st.className = "api-hint err"; }
  else if (a.enabled) { st.textContent = `Running — ${a.base_url} (OpenAI-compatible, /chat/completions, /models)`; st.className = "api-hint ok"; }
  else if (a.want) { st.textContent = "Starting…"; st.className = "api-hint"; }
  else { st.textContent = "Off — flip the checkbox to serve an OpenAI-compatible endpoint on localhost."; st.className = "api-hint"; }
}
function applyApi() {
  const enabled = !!$("#api-enabled").checked;
  let port = parseInt($("#api-port").value, 10);
  if (!Number.isFinite(port) || port < 1024 || port > 65535) port = state.api.port || 8790;
  send({ cmd: "toggle_api", enabled, port });
}
async function copyText(text, label) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
    else { const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); }
    toast("ok", `${label} copied`);
  } catch { toast("warn", "Copy failed — select the field manually"); }
}
function renderFallbackList() {
  const wrap = $("#fallback-list");
  const draft = state.settingsDraft || [];
  wrap.innerHTML = "";
  if (!draft.length) { wrap.innerHTML = `<div class="fb-empty">No fallback models yet — the selected model will be used alone.</div>`; return; }
  draft.forEach((id, i) => {
    const m = modelById(id);
    const row = document.createElement("div");
    row.className = "fb-row";
    row.innerHTML =
      badgeHtml(m ? m.provider : "") +
      `<span class="fb-n">${i + 1}</span>` +
      `<span class="fb-label">${esc(m ? m.label : id)}</span>` +
      `<span class="fb-id">${esc(id)}</span>` +
      `<button class="icon-btn" data-act="up" title="Move up"><svg viewBox="0 0 16 16"><path d="M8 12V4M4.5 7.5L8 4l3.5 3.5"/></svg></button>` +
      `<button class="icon-btn" data-act="down" title="Move down"><svg viewBox="0 0 16 16"><path d="M8 4v8M4.5 8.5L8 12l3.5-3.5"/></svg></button>` +
      `<button class="icon-btn del" data-act="del" title="Remove"><svg viewBox="0 0 16 16"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg></button>`;
    row.querySelector('[data-act="up"]').addEventListener("click", () => { if (i > 0) { const d = state.settingsDraft; [d[i - 1], d[i]] = [d[i], d[i - 1]]; renderFallbackList(); } });
    row.querySelector('[data-act="down"]').addEventListener("click", () => { const d = state.settingsDraft; if (i < d.length - 1) { [d[i + 1], d[i]] = [d[i], d[i + 1]]; renderFallbackList(); } });
    row.querySelector('[data-act="del"]').addEventListener("click", () => { state.settingsDraft.splice(i, 1); renderFallbackList(); });
    wrap.appendChild(row);
  });
}
function addFallbackFromInput() {
  const inp = $("#fallback-add-input");
  const q = inp.value.trim().toLowerCase();
  if (!q) return;
  if (!state.settingsDraft) state.settingsDraft = [];
  let hit = state.models.find((m) => m.id.toLowerCase() === q) ||
            state.models.find((m) => m.label.toLowerCase() === q) ||
            state.models.find((m) => m.id.toLowerCase().includes(q) || m.label.toLowerCase().includes(q));
  if (!hit) { toast("warn", `No model matches "${inp.value.trim()}"`); return; }
  if (state.settingsDraft.includes(hit.id)) { toast("warn", "Already in the fallback chain"); return; }
  state.settingsDraft.push(hit.id);
  inp.value = "";
  renderFallbackList();
  renderFallbackDatalist();
}
function renderFallbackDatalist() {
  const dl = $("#model-datalist");
  dl.innerHTML = "";
  for (const m of state.models) {
    const opt = document.createElement("option");
    opt.value = m.label;
    opt.label = m.id;
    dl.appendChild(opt);
  }
}
function saveSettings() {
  const draft = state.settingsDraft || [];
  state.fallback = draft.slice();
  send({ cmd: "set_fallback", models: draft });
  renderFallbackText();
  closeSettings();
  toast("ok", "Fallback chain saved");
}

/* ------------------------------------------------------------------ auth / cookies popup */
function normAuth(a) {
  const blank = { ok: false, user: "", error: "", checked: true };
  const out = { perplexity: { ...blank }, deepseek: { ...blank } };
  if (a && typeof a === "object") {
    for (const p of ["perplexity", "deepseek"]) {
      const x = a[p];
      if (x && typeof x === "object") out[p] = { ok: !!x.ok, user: String(x.user || ""), error: String(x.error || ""), checked: x.checked !== false };
    }
  }
  return out;
}
function authUsable() { return !!(state.auth.perplexity.ok || state.auth.deepseek.ok); }
function updateAuthBadge() {
  const b = $("#btn-auth");
  if (!b) return;
  const p = !!(state.auth.perplexity && state.auth.perplexity.ok);
  const d = !!(state.auth.deepseek && state.auth.deepseek.ok);
  if (!p && !d) return; // before first check: leave the icon plain
  b.dataset.state = p && d ? "ok" : (p || d ? "warn" : "bad");
  b.title = `Sessions — Perplexity: ${p ? "connected" : "expired"} · DeepSeek: ${d ? "connected" : "expired"}`;
}
function setExtState(x) {
  if (!x || typeof x !== "object") return;
  state.ext = {
    paired: !!x.paired, port: Number(x.port || 0), last_sync: x.last_sync || null,
    sync_requested: Number(x.sync_requested || 0),
  };
  renderExtRow();
  renderExtSettings();
}
function renderExtRow() {
  const dot = $("#auth-dot-ext");
  const meta = $("#auth-ext-meta");
  if (!dot || !meta) return;
  const ext = state.ext || {};
  const ls = ext.last_sync;
  if (ls && ls.results) {
    const parts = [];
    for (const p of ["perplexity", "deepseek"]) {
      const r = ls.results[p];
      if (r) parts.push(`${providerLabel(p)} ${r.ok ? "✓" : "✗"}`);
    }
    const when = fmtWhen(new Date((ls.at || 0) * 1000).toISOString());
    const anyOk = Object.values(ls.results).some((r) => r && r.ok);
    dot.className = "auth-dot " + (anyOk ? "ok" : "err");
    meta.textContent = `synced ${parts.join(" · ")}${when ? " · " + when : ""}`;
    meta.title = "Cookies pushed from the browser extension";
  } else if (ext.paired) {
    dot.className = "auth-dot ok";
    meta.textContent = "paired · waiting for a sync";
    meta.title = `Listening on 127.0.0.1:${ext.port}`;
  } else {
    dot.className = "auth-dot wait";
    meta.textContent = ext.port ? "not paired yet — open the extension" : "offline";
    meta.title = ext.port ? `Extension pairs automatically on 127.0.0.1:${ext.port}` : "";
  }
}
function openAuthModal(mode, manual) {
  state.authOpen = true;
  state.authManual = !!manual;
  state.authError = "";
  if (mode) state.authMode = mode;
  else if (!state.auth[state.provider] || !state.auth[state.provider].ok) state.authMode = state.auth.perplexity.ok ? "deepseek" : "perplexity";
  else state.authMode = state.provider === "deepseek" ? "deepseek" : "perplexity";
  $("#auth-modal").classList.remove("hidden");
  renderAuth();
  setTimeout(() => { if (authUsable()) $("#auth-input").focus(); }, 40);
}
function closeAuthModal() {
  if (!authUsable()) return; // nothing connected — the field stays up
  state.authOpen = false;
  state.authBusy = false;
  state.authError = "";
  $("#auth-modal").classList.add("hidden");
  $("#auth-input").value = "";
}
function setAuthMode(mode) {
  if (state.authBusy) return;
  state.authMode = mode === "deepseek" ? "deepseek" : "perplexity";
  state.authError = "";
  renderAuth();
}
function renderAuth() {
  const pplx = state.auth.perplexity;
  const ds = state.auth.deepseek;
  const paint = (key, info) => {
    const dot = $(key === "perplexity" ? "#auth-dot-pplx" : "#auth-dot-ds");
    const meta = $(key === "perplexity" ? "#auth-pplx-meta" : "#auth-ds-meta");
    dot.className = "auth-dot " + (info.ok ? "ok" : (info.checked ? "err" : "wait"));
    if (info.ok) meta.textContent = info.user || "connected";
    else if (!info.checked) meta.textContent = "checking…";
    else meta.textContent = short(info.error || "not connected", 72);
    meta.title = info.ok ? (info.user || "connected") : (info.error || "");
  };
  paint("perplexity", pplx);
  paint("deepseek", ds);
  renderExtRow();

  const usable = authUsable();
  const cur = state.authMode;
  $$("#auth-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === cur));
  $("#auth-field-pplx").classList.toggle("hidden", cur !== "perplexity");
  $("#auth-field-ds").classList.toggle("hidden", cur !== "deepseek");
  $("#auth-input").placeholder = cur === "perplexity"
    ? "__Secure-next-auth.session-token=…  (or the whole cookie line)"
    : "userToken value…";
  $("#auth-verify").innerHTML = cur === "perplexity" ? "Verify &amp; connect Perplexity" : "Verify &amp; connect DeepSeek";
  $("#auth-verify").disabled = state.authBusy;

  const title = $("#auth-title");
  const sub = $("#auth-sub");
  if (!pplx.ok && !ds.ok) {
    title.textContent = "Connect your account";
    sub.textContent = "No working session found. Paste a fresh Perplexity cookie — or switch to DeepSeek and paste a token. If the geepsick browser extension is installed, logging in at perplexity.ai / chat.deepseek.com syncs it here automatically.";
  } else if (!state.auth[state.provider] || !state.auth[state.provider].ok) {
    title.textContent = providerLabel(state.provider) + " session expired";
    sub.textContent = `${providerLabel(state.provider)} rejected the stored session. Paste a fresh one below, or keep working on ${providerLabel(state.provider === "deepseek" ? "perplexity" : "deepseek")} meanwhile.`;
  } else if (cur === "deepseek" && !ds.ok) {
    title.textContent = "Connect DeepSeek";
    sub.textContent = "Paste a DeepSeek userToken to use DeepSeek as a second provider.";
  } else if (cur === "perplexity" && !pplx.ok) {
    title.textContent = "Perplexity session expired";
    sub.textContent = "Perplexity rejected the stored cookie. Paste a fresh one and it gets verified live before saving — or switch to DeepSeek without pasting anything.";
  } else {
    title.textContent = "Sessions";
    sub.textContent = "Both sessions are live. Paste a new cookie any time to replace the stored one.";
  }

  const errBox = $("#auth-error");
  if (state.authError) { errBox.textContent = state.authError; errBox.classList.remove("hidden"); }
  else { errBox.classList.add("hidden"); errBox.textContent = ""; }

  const uds = $("#auth-use-ds");
  if (cur === "perplexity" && !pplx.ok) {
    uds.classList.remove("hidden");
    uds.textContent = ds.ok ? "Continue with DeepSeek" : "Use DeepSeek instead";
  } else {
    uds.classList.add("hidden");
  }
  $("#auth-close").classList.toggle("hidden", !usable);
  const ver = $("#auth-verify");
  ver.innerHTML = state.authBusy
    ? "Checking…"
    : (cur === "perplexity" ? "Verify &amp; connect Perplexity" : "Verify &amp; connect DeepSeek");
}
function submitCookie() {
  if (state.authBusy) return;
  const value = $("#auth-input").value.trim();
  if (!value) { state.authError = state.authMode === "perplexity" ? "Paste the Perplexity session cookie first." : "Paste the DeepSeek token first."; renderAuth(); $("#auth-input").focus(); return; }
  state.authBusy = true;
  state.authError = "";
  const prov = state.authMode;
  state.auth[prov].checked = false;
  renderAuth();
  send({ cmd: "set_cookie", provider: prov, value });
}
function useDeepSeekInstead() {
  if (state.authBusy) return;
  if (state.auth.deepseek.ok) {
    if (state.provider !== "deepseek") send({ cmd: "set_provider", provider: "deepseek" });
    toast("ok", "Using DeepSeek");
    closeAuthModal();
    return;
  }
  setAuthMode("deepseek");
  setTimeout(() => $("#auth-input").focus(), 30);
}

/* ------------------------------------------------------------------ chat history */
function hlText(text, q) {
  const t = String(text == null ? "" : text);
  if (!q) return esc(t);
  const i = t.toLowerCase().indexOf(q.toLowerCase());
  if (i < 0) return esc(t);
  return esc(t.slice(0, i)) + "<mark>" + esc(t.slice(i, i + q.length)) + "</mark>" + esc(t.slice(i + q.length));
}
function chatItemEl(c) {
  const m = modelById(c.model);
  const provKey = (m && m.provider) || (c.provider === "deepseek" ? "DEEPSEEK" : "PERPLEXITY");
  const el = document.createElement("div");
  el.className = "chat-item" + (c.id === state.chatId ? " active" : "") + (c.archived ? " archived" : "");
  el.dataset.id = c.id;
  el.title = `${c.title}\n${c.url || ""}`;
  const ws = c.workspace ? baseName(c.workspace) : "";
  el.innerHTML =
    `<button type="button" class="ci-main">` +
      `<span class="ci-title">` +
        (c.pinned ? `<svg class="ci-pin" viewBox="0 0 16 16"><path d="M8 2.4l5.6 5.6L8 13.6 2.4 8z"/></svg>` : "") +
        `<span class="t">${esc(c.title || "(untitled)")}</span>` +
      `</span>` +
      `<span class="ci-meta">${badgeHtml(provKey)}<span>${esc(m ? m.label : (c.model || "?"))}</span><span>·</span><span>${esc(fmtWhen(c.updated))}</span>` +
        (ws ? `<span class="ci-ws" title="${esc(c.workspace || "")}">${esc(ws)}</span>` : "") +
      `</span>` +
    `</button>` +
    `<span class="ci-acts">` +
      `<button type="button" class="ci-act" data-act="pin" title="${c.pinned ? "Unpin" : "Pin to top"}"><svg viewBox="0 0 16 16"><circle cx="8" cy="4.6" r="2.1"/><path d="M8 6.7v6.6M5.8 4.6h4.4"/></svg></button>` +
      `<button type="button" class="ci-act" data-act="rename" title="Rename"><svg viewBox="0 0 16 16"><path d="M2.8 13.2l.5-2.6L10.6 3.3l2.1 2.1-7.3 7.3-2.6.5zM9.4 4.5l2.1 2.1"/></svg></button>` +
      `<button type="button" class="ci-act" data-act="archive" title="${c.archived ? "Restore from archive" : "Archive"}"><svg viewBox="0 0 16 16"><rect x="2.2" y="3" width="11.6" height="3" rx="0.9"/><path d="M3.4 6v6.3c0 .4.3.7.7.7h7.8c.4 0 .7-.3.7-.7V6M6.4 8.6h3.2"/></svg></button>` +
    `</span>`;
  el.querySelector(".ci-main").addEventListener("click", () => { if (!state.busy) send({ cmd: "open_chat", id: c.id }); });
  el.querySelectorAll(".ci-act").forEach((btn) => btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const act = btn.dataset.act;
    if (act === "pin") send({ cmd: "pin_chat", id: c.id, pinned: !c.pinned });
    else if (act === "rename") openRename(c.id, c.title || "");
    else if (act === "archive") send({ cmd: "archive_chat", id: c.id, archived: !c.archived });
  }));
  return el;
}
function renderChats() {
  const wrap = $("#chat-list");
  if (!wrap) return;
  wrap.innerHTML = "";
  const chats = state.chats || [];
  const anyArch = chats.some((c) => c.archived);
  const archBtn = $("#archived-toggle");
  if (archBtn) {
    archBtn.classList.toggle("hidden", !(anyArch && opt("chat_org")));
    archBtn.textContent = state.showArchived ? "hide archived" : "show archived";
    archBtn.classList.toggle("active", state.showArchived);
  }
  if (state.searchResults !== null) {
    const q = state.chatQuery || "";
    const res = state.searchResults || [];
    if (!res.length) { wrap.innerHTML = `<div class="chat-empty">No chats match "${esc(q)}".</div>`; return; }
    const head = document.createElement("div");
    head.className = "sr-count";
    head.textContent = `${res.length} chat(s) match "${q}"`;
    wrap.appendChild(head);
    for (const r of res) {
      const m = modelById(r.model);
      const provKey = (m && m.provider) || (r.provider === "deepseek" ? "DEEPSEEK" : "PERPLEXITY");
      const el = document.createElement("div");
      el.className = "sr-item";
      const hit0 = (r.hits && r.hits[0]) || null;
      el.innerHTML =
        `<div class="sr-title">${hlText(r.title || "(untitled)", q)}</div>` +
        `<div class="sr-meta">${badgeHtml(provKey)}<span>${esc(m ? m.label : (r.model || "?"))}</span><span>·</span><span>${esc(fmtWhen(r.updated))}</span></div>` +
        (r.hits || []).slice(0, 2).map((h) => `<div class="sr-hit"><em>${esc(h.role || "")}</em>${hlText(h.snippet || "", q)}</div>`).join("");
      el.addEventListener("click", () => {
        if (state.busy) return;
        const msg = { cmd: "open_chat", id: r.id };
        if (hit0) msg.focus_index = hit0.index;
        send(msg);
      });
      wrap.appendChild(el);
    }
    return;
  }
  if (!chats.length) { wrap.innerHTML = `<div class="chat-empty">No chats yet — your sessions will appear here.</div>`; return; }
  const visible = chats.filter((c) => state.showArchived || !c.archived);
  const pinned = visible.filter((c) => c.pinned && !c.archived);
  const normal = visible.filter((c) => !c.pinned && !c.archived);
  const archived = visible.filter((c) => c.archived);
  const addGroup = (label, list) => {
    if (!list.length) return;
    if (label) {
      const g = document.createElement("div");
      g.className = "chat-group-label";
      g.textContent = label;
      wrap.appendChild(g);
    }
    for (const c of list) wrap.appendChild(chatItemEl(c));
  };
  addGroup(pinned.length ? "Pinned" : "", pinned);
  addGroup((pinned.length || archived.length) ? "Chats" : "", normal);
  addGroup("Archived", archived);
}

/* ------------------------------------------------------------------ transcript */
const transcript = () => $("#transcript");
function nearBottom() {
  const t = transcript();
  return t.scrollHeight - t.scrollTop - t.clientHeight < 110;
}
function scrollBottom(force) {
  const t = transcript();
  if (force || nearBottom()) t.scrollTop = t.scrollHeight;
  updateToBottom();
}
function updateToBottom() {
  const t = transcript();
  const far = t.scrollHeight - t.scrollTop - t.clientHeight > 220;
  $("#btn-bottom").classList.toggle("hidden", !far);
}
function timeLabel() { return `<span class="stamp">${nowTime()}</span>`; }
function stampHtml(ts) { return ts ? `<span class="stamp" title="${esc(String(ts))}">${esc(relTime(ts))}</span>` : ""; }
function dateSepEl(ts) {
  const el = document.createElement("div");
  el.className = "date-sep";
  el.textContent = dateLabel(ts);
  return el;
}
function appendFileCards(parent, files) {
  const list = (files || []).filter((f) => f && typeof f === "object" && f.url);
  if (!list.length) return;
  const wrap = document.createElement("div");
  wrap.className = "file-cards";
  for (const f of list.slice(0, 12)) {
    const card = document.createElement("div");
    card.className = "file-card";
    const size = f.size ? fmtBytes(Number(f.size)) : "";
    card.innerHTML =
      `<span class="fc-ico"><svg viewBox="0 0 16 16"><path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3M6 8h4M6 10.4h4"/></svg></span>` +
      `<span class="fc-body"><b>${esc(f.name || "file")}</b><small>${esc([size, String(f.type || "").toLowerCase()].filter(Boolean).join(" · ") || "generated file")}</small></span>` +
      `<button type="button" class="fc-btn fc-open" data-open="${esc(f.url)}">Open</button>` +
      `<button type="button" class="fc-btn fc-save" title="Download into the workspace" data-url="${esc(f.url)}" data-name="${esc(f.name || "file")}" data-asset="${esc(f.asset_id || "")}">Save to workspace</button>`;
    wrap.appendChild(card);
  }
  parent.appendChild(wrap);
}

function appendUser(text, ts) {
  const w = transcript().querySelector(".welcome");
  if (w) w.remove();
  if (opt("timestamps") && ts) {
    const last = transcript().querySelectorAll(".date-sep");
    const lastSep = last.length ? last[last.length - 1] : null;
    const lk = lastSep ? (lastSep.dataset.dkey || "") : "";
    if (dateKey(ts) !== lk) {
      const sep = dateSepEl(ts);
      sep.dataset.dkey = dateKey(ts);
      transcript().appendChild(sep);
    }
  }
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = `<div><div class="bubble">${esc(text)}</div>${timeLabel()}</div>`;
  transcript().appendChild(el);
  state.transcript.push({ role: "user", text, ts: ts || new Date().toISOString() });
  scrollBottom(true);
  updateSidePlan();
}
function appendAssistant(text, files) {
  const pin = nearBottom();
  const el = document.createElement("div");
  el.className = "msg assistant";
  el.innerHTML = `<div class="avatar"></div><div class="content"><div class="md">${renderMarkdown(text)}</div></div>`;
  const content = el.querySelector(".content");
  appendFileCards(content, files);
  transcript().appendChild(el);
  state.transcript.push({ role: "assistant", text, files: files && files.length ? files : undefined, ts: new Date().toISOString() });
  if (pin) scrollBottom(true); else updateToBottom();
  bindCopy(el);
  updateSidePlan();
}
function removeStream() {
  if (state.streamEl) { try { state.streamEl.remove(); } catch (_) {} state.streamEl = null; }
}
function updateStream(text) {
  if (!state.streamEl) {
    const el = document.createElement("div");
    el.className = "msg assistant streaming";
    el.innerHTML = `<div class="avatar"></div><div class="content"></div>`;
    transcript().appendChild(el);
    state.streamEl = el;
  }
  const c = state.streamEl.querySelector(".content");
  c.innerHTML = esc(text) + `<span class="cursor-blink"></span>`;
  scrollBottom(false);
}
function diffHtml(diff, path) {
  const lines = String(diff || "").split("\n");
  let add = 0, del = 0;
  const body = [];
  for (const ln of lines) {
    let cls = "d-ln d-ctx";
    if (ln.startsWith("+++") || ln.startsWith("---")) cls = "d-ln d-file";
    else if (ln.startsWith("@@")) cls = "d-ln d-hunk";
    else if (ln.startsWith("+")) { cls = "d-ln d-add"; add++; }
    else if (ln.startsWith("-")) { cls = "d-ln d-del"; del++; }
    body.push(`<span class="${cls}">${esc(ln) || " "}</span>`);
  }
  const p = String(path || "");
  return `<div class="diff"><div class="diff-bar">` +
    `<span class="diff-path">${esc(p || "change")}</span>` +
    `<span class="diff-stat"><span class="ds-a">+${add}</span> <span class="ds-d">−${del}</span></span>` +
    `<button type="button" class="diff-open" data-path="${esc(p)}">Open</button>` +
    `<button type="button" class="diff-toggle">Hide</button></div>` +
    `<div class="diff-body">${body.join("")}</div></div>`;
}
function appendTool(name, preview) {
  const pin = nearBottom();
  const el = document.createElement("div");
  el.className = "tool-call spin";
  el.innerHTML =
    `<div class="tool-line"><span class="t-ico"><svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.6v3h-3"/></svg></span><span class="t-name">${esc(name)}</span><span class="t-args">${esc(preview || "")}</span></div>`;
  transcript().appendChild(el);
  state.transcript.push({ role: "tool", name, preview: preview || "", result: "", pending: true });
  if (pin) scrollBottom(true); else updateToBottom();
  updateSidePlan();
  return el;
}
function finishTool(p) {
  const name = p.name || "";
  const isError = !!p.error;
  const result = p.result;
  // mirror into state.transcript: update the last pending tool entry with this name
  let entry = null;
  for (let i = state.transcript.length - 1; i >= 0; i--) {
    const m = state.transcript[i];
    if (m && m.role === "tool" && m.pending && m.name === name) { entry = m; break; }
  }
  if (!entry) { entry = { role: "tool", name, preview: p.preview || "" }; state.transcript.push(entry); }
  entry.result = String(result || "");
  entry.error = isError;
  entry.pending = false;
  if (p.cp != null) entry.cp = p.cp;
  if (p.diff) { entry.diff = p.diff; entry.path = p.path || ""; }
  const pin = nearBottom();
  const calls = transcript().querySelectorAll(".tool-call.spin");
  const call = calls[calls.length - 1];
  if (call) {
    call.classList.remove("spin");
    const res = document.createElement("div");
    res.className = "tool-res " + (isError ? "error" : "done");
    res.textContent = isError ? String(result || "ERROR").replace(/^ERROR:\s*/, "") : short(String(result || "ok"), 240);
    call.appendChild(res);
    if (p.diff) {
      const tmp = document.createElement("div");
      tmp.innerHTML = diffHtml(p.diff, p.path);
      call.appendChild(tmp.firstElementChild);
    }
    if (isError) {
      const tools = document.createElement("div");
      tools.className = "msg-tools";
      tools.innerHTML = `<button type="button" class="msg-tool tool-retry" data-retry="${esc(name)}" title="Retry this exact tool call">↻ Retry</button>`;
      call.appendChild(tools);
    }
  }
  if (pin) scrollBottom(true); else updateToBottom();
  updateSidePlan();
}
function buildNote(text, cls) {
  const el = document.createElement("div");
  el.className = "note " + (cls || "");
  const icon = cls === "error"
    ? `<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M8 5v3.6M8 11v.2"/></svg>`
    : (cls === "good"
      ? `<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M5.2 8.3l1.9 1.9 3.7-4.2"/></svg>`
      : `<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/><path d="M8 7.4v3.4M8 4.8v.2"/></svg>`);
  el.innerHTML = `<span class="note-ico">${icon}</span><span>${esc(text)}</span>`;
  return el;
}
function appendNote(text, cls) {
  const pin = nearBottom();
  transcript().appendChild(buildNote(text, cls));
  if (pin) scrollBottom(true); else updateToBottom();
}

function welcome(resumed) {
  const t = transcript();
  t.innerHTML = "";
  state.planEl = null;
  state.transcript = [];
  const el = document.createElement("div");
  el.className = "welcome";
  if (resumed) {
    el.innerHTML =
      `<div class="w-orb"></div>` +
      `<h1>Chat resumed</h1>` +
      `<p>You are continuing an earlier thread on ${esc(providerHost(state.provider))}. Type a follow-up and the agent picks up where it left off.</p>` +
      `<div class="ws-note">Chat link: <code>${esc(state.chatUrl || "—")}</code></div>`;
  } else {
    el.innerHTML =
      `<div class="w-orb"></div>` +
      `<h1>What are we building?</h1>` +
      `<p>geepsick is a real coding agent running on your PC, powered by your own Perplexity or DeepSeek account — no API key. The live preview on the right reloads itself as the agent writes files.</p>` +
      `<div class="cards">` +
      `<div class="wcard"><span class="wc-ico"><svg viewBox="0 0 16 16"><path d="M5 3.2l8 4.8-8 4.8V3.2z"/></svg></span><b>Task</b><span>One prompt. The agent loops with tools until the task is done.</span><em><kbd>Enter</kbd> run</em></div>` +
      `<div class="wcard"><span class="wc-ico"><svg viewBox="0 0 16 16"><path d="M2.6 13.4l.6-3L11 2.6l2.4 2.4-7.8 7.8-3 .6zM9.6 4l2.4 2.4"/></svg></span><b>Build</b><span>Plan → approve → milestones → verify → review by a second model.</span><em>plan first</em></div>` +
      `<div class="wcard"><span class="wc-ico"><svg viewBox="0 0 16 16"><rect x="1.8" y="2.8" width="12.4" height="10.4" rx="2"/><path d="M1.8 6h12.4"/></svg></span><b>Preview + Files</b><span>Watch the site render live; click or drag files from the tree.</span><em>right panel</em></div>` +
      `</div>` +
      `<div class="ws-note">Workspace: <code>${esc(state.dir || "—")}</code> · every new chat opens a fresh thread on ${esc(providerHost(state.provider))}</div>`;
  }
  t.appendChild(el);
  if (state.build) renderPlanCard();
  updateSidePlan();
}

/* Re-render a saved chat's history (user / tool / assistant / note entries) from the bridge. */
function focusMessage(idx) {
  const t = transcript();
  const el = t.querySelector(`[data-index="${Number(idx)}"]`);
  if (!el) return;
  try { el.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (_) { el.scrollIntoView(); }
  el.classList.add("flash");
  setTimeout(() => el.classList.remove("flash"), 1800);
}

function renderTranscript(msgs, focusIndex) {
  const t = transcript();
  t.innerHTML = "";
  state.planEl = null;
  state.streamEl = null;
  state.transcript = Array.isArray(msgs) ? msgs.slice() : [];
  let shown = 0;
  let curDate = "";
  const list = Array.isArray(msgs) ? msgs : [];
  list.forEach((m, i) => {
    if (!m || typeof m !== "object") return;
    const role = String(m.role || "");
    if (opt("timestamps") && m.ts) {
      const dk = dateKey(m.ts);
      if (dk && dk !== curDate) {
        curDate = dk;
        const sep = dateSepEl(m.ts);
        sep.dataset.dkey = dk;
        t.appendChild(sep);
      }
    }
    if (role === "user") {
      const el = document.createElement("div");
      el.className = "msg user";
      el.dataset.index = i;
      el.innerHTML = `<div><div class="bubble">${esc(String(m.text || ""))}</div>${stampHtml(m.ts)}</div>`;
      t.appendChild(el);
      shown++;
    } else if (role === "tool") {
      const el = document.createElement("div");
      el.className = "tool-call";
      el.dataset.index = i;
      el.innerHTML =
        `<div class="tool-line"><span class="t-ico"><svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.6v3h-3"/></svg></span><span class="t-name">${esc(String(m.name || ""))}</span><span class="t-args">${esc(String(m.preview || ""))}</span></div>`;
      const res = document.createElement("div");
      const raw = String(m.result || "");
      res.className = "tool-res " + (m.error ? "error" : "done");
      res.textContent = m.error ? raw.replace(/^ERROR:\s*/, "") : short(raw || "ok", 240);
      el.appendChild(res);
      if (m.diff) {
        const tmp = document.createElement("div");
        tmp.innerHTML = diffHtml(m.diff, m.path || "");
        el.appendChild(tmp.firstElementChild);
      }
      if (m.error) {
        const tools = document.createElement("div");
        tools.className = "msg-tools";
        tools.innerHTML = `<button type="button" class="msg-tool tool-retry" data-retry="${esc(String(m.name || ""))}" title="Retry this tool call">↻ Retry</button>`;
        el.appendChild(tools);
      }
      if (typeof m.cp === "number") {
        const tools = document.createElement("div");
        tools.className = "msg-tools";
        tools.innerHTML = `<button type="button" class="msg-tool rewind-btn" data-rewind="${i}" title="Rewind to before this tool call — undo this file change and everything after it">↺ Undo this change</button>`;
        el.appendChild(tools);
      }
      t.appendChild(el);
      shown++;
    } else if (role === "assistant") {
      const el = document.createElement("div");
      el.className = "msg assistant";
      el.dataset.index = i;
      el.innerHTML = `<div class="avatar"></div><div class="content"><div class="md">${renderMarkdown(String(m.text || ""))}</div></div>`;
      const content = el.querySelector(".content");
      appendFileCards(content, m.files || []);
      const canRewind = i < list.length - 1;
      const tools = document.createElement("div");
      tools.className = "msg-tools";
      tools.innerHTML =
        (canRewind ? `<button type="button" class="msg-tool rewind-btn" data-rewind="${i + 1}" title="Rewind here — undo file changes made after this answer and trim the chat">↺ Rewind here</button>` : "") +
        stampHtml(m.ts);
      if (tools.innerHTML) content.appendChild(tools);
      t.appendChild(el);
      bindCopy(el);
      shown++;
    } else if (role === "note") {
      const text = String(m.text || "");
      if (!text) return;
      const el = buildNote(text, m.kind || (text.startsWith("error:") ? "error" : ""));
      el.dataset.index = i;
      t.appendChild(el);
      shown++;
    }
  });
  if (!shown) { welcome(true); return; }
  t.scrollTop = t.scrollHeight;
  updateToBottom();
  updateSidePlan();
  if (focusIndex != null) focusMessage(focusIndex);
}

/* ------------------------------------------------------------------ plan card */
function renderPlanCard() {
  const b = state.build;
  if (!b) return;
  const t = transcript();
  if (!state.planEl || !document.body.contains(state.planEl)) {
    const w = t.querySelector(".welcome");
    if (w) w.remove();
    state.planEl = document.createElement("div");
    state.planEl.className = "plan-card";
    t.appendChild(state.planEl);
  }
  const ms = b.milestones || [];
  const done = ms.filter((m) => m.done).length;
  const el = state.planEl;
  el.innerHTML = "";
  const head = document.createElement("div");
  head.className = "plan-head";
  head.innerHTML = `<span class="plan-badge">plan</span><span class="plan-title">${esc(b.title || "Build plan")}</span><span class="plan-count">${done}/${ms.length} done</span>`;
  el.appendChild(head);
  if (b.spec) {
    const spec = document.createElement("div");
    spec.className = "plan-spec";
    spec.textContent = b.spec;
    el.appendChild(spec);
  }
  const list = document.createElement("div");
  list.className = "plan-list";
  ms.forEach((m, i) => {
    const item = document.createElement("div");
    const cls = m.done ? "ok" : (m.failed ? "fail" : ((state.busy && b.current === i) ? "cur" : ""));
    item.className = "plan-item " + cls;
    const mark = m.done ? "✓" : (m.failed ? "✗" : (i + 1));
    item.innerHTML =
      `<span class="pi-mark">${mark}</span>` +
      `<span class="pi-body"><span class="pi-title"><span class="pi-id">${esc(m.id)}</span>${esc(m.title)}</span><span class="pi-acc">${esc(m.note || m.acceptance || "")}</span></span>`;
    list.appendChild(item);
  });
  el.appendChild(list);
  const actions = document.createElement("div");
  actions.className = "plan-actions";
  actions.id = "plan-actions";
  el.appendChild(actions);
  renderPlanActions();
  updateBuildPill();
  scrollBottom(true);
}
function renderPlanActions() {
  const box = $("#plan-actions");
  if (!box) return;
  const b = state.build;
  box.innerHTML = "";
  if (!b) return;
  const allDone = (b.milestones || []).every((m) => m.done);
  const mk = (label, cls, fn) => {
    const btn = document.createElement("button");
    btn.className = "btn " + cls + " small";
    btn.textContent = label;
    btn.addEventListener("click", fn);
    return btn;
  };
  if (state.awaitingApproval && !state.autoYes) {
    const rej = mk("Reject", "ghost", () => {
      if (state.approvalBusy) return;
      state.approvalBusy = true; state.awaitingApproval = false;
      send({ cmd: "approve_plan", approve: false });
      appendNote("Plan rejected — edit the request and start a new build.", "warn");
      renderPlanActions();
    });
    const ok = mk("Approve & build", "primary", () => {
      if (state.approvalBusy) return;
      state.approvalBusy = true; state.awaitingApproval = false;
      send({ cmd: "approve_plan", approve: true });
      appendNote("Plan approved — autopilot is running the milestones.", "good");
      renderPlanActions();
    });
    rej.disabled = state.approvalBusy; ok.disabled = state.approvalBusy;
    box.appendChild(rej); box.appendChild(ok);
  } else if (!state.busy && !allDone && !state.awaitingApproval) {
    box.appendChild(mk("Continue build", "ghost", () => startRun("continue_build", "")));
  }
}
function updateBuildPill() {
  const pill = $("#build-pill");
  const b = state.build;
  if (!b || !state.busy) { pill.classList.add("hidden"); return; }
  const ms = b.milestones || [];
  const done = ms.filter((m) => m.done).length;
  const pct = ms.length ? Math.round((done / ms.length) * 100) : 0;
  pill.classList.remove("hidden");
  $("#build-fill").style.width = pct + "%";
  $("#build-label").textContent = `Build ${done}/${ms.length}`;
}

/* ------------------------------------------------------------------ side session plan */
function openFileInViewer(path) {
  if (!path) return;
  const ext = (String(path).split(".").pop() || "").toLowerCase();
  state.selFile = path;
  if (["html", "htm", "svg", "png", "jpg", "jpeg", "gif", "webp", "css", "js", "json", "md", "txt", "csv"].includes(ext)) {
    openPreview(path);
  } else {
    setRightTab("files");
    renderTree();
  }
}
function updateSidePlan() {
  const steps = $("#sp-steps");
  const filesBox = $("#sp-files");
  const statusEl = $("#sp-status");
  if (!steps || !statusEl) return;
  const list = state.transcript || [];
  const stepsHtml = [];
  const seen = new Set();
  const fileItems = [];
  for (const m of list) {
    if (!m || typeof m !== "object") continue;
    if (m.role === "user" && m.text) {
      stepsHtml.push(`<div class="sp-step prompt"><span class="sp-ico">▸</span><span class="sp-txt">${esc(short(m.text, 64))}</span></div>`);
    } else if (m.role === "tool") {
      const st = m.pending ? "run" : (m.error ? "err" : "ok");
      const mark = m.pending ? "…" : (m.error ? "✗" : "✓");
      stepsHtml.push(`<div class="sp-step ${st}"><span class="sp-ico">${mark}</span><span class="sp-txt"><b>${esc(String(m.name || "tool"))}</b>${esc(short(String(m.preview || ""), 44))}</span></div>`);
      if (m.diff && m.path && !seen.has(m.path)) { seen.add(m.path); fileItems.push(m.path); }
    } else if (m.role === "assistant" && Array.isArray(m.files)) {
      for (const f of m.files) {
        if (f && f.name && !f.url && !seen.has(f.name)) { seen.add(f.name); fileItems.push(f.name); }
      }
    }
  }
  const status = state.paused && state.busy ? "paused" : (state.busy ? "running" : (stepsHtml.length ? "done" : "idle"));
  statusEl.textContent = status;
  statusEl.className = "sp-status " + status;
  if (stepsHtml.length) steps.innerHTML = stepsHtml.slice(-40).join("");
  else steps.innerHTML = `<span class="sp-empty">No steps yet — run a task to track progress here.</span>`;
  steps.scrollTop = steps.scrollHeight;
  if (filesBox) {
    filesBox.innerHTML = "";
    for (const p of fileItems.slice(-14)) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "sp-file";
      chip.title = p + " — open in the viewer";
      chip.textContent = baseName(p);
      chip.addEventListener("click", () => openFileInViewer(p));
      filesBox.appendChild(chip);
    }
  }
}

/* ------------------------------------------------------------------ markdown */
function renderInline(escaped) {
  // split on ** first so bold can wrap inline code spans ( **Step 1: `file.html`** )
  const boldParts = escaped.split("**");
  return boldParts.map((seg, bi) => {
    const isBold = bi % 2 === 1;
    const codeParts = seg.split(/(`[^`\n]+`)/);
    const html = codeParts.map((p, i) => {
      if (i % 2 === 1) return `<code class="inline">${p.slice(1, -1)}</code>`;
      return p.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a data-href="$2">$1</a>');
    }).join("");
    return isBold ? `<strong>${html}</strong>` : html;
  }).join("");
}
function renderBlocks(escaped) {
  const lines = escaped.split("\n");
  let html = "";
  let para = [];
  let list = null;
  const flushPara = () => { if (para.length) { html += `<p>${para.map(renderInline).join("<br>")}</p>`; para = []; } };
  const flushList = () => { if (list) { html += `</${list}>`; list = null; } };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    const h = line.match(/^\s{0,3}(#{1,4})\s+(.*)$/);
    const ul = line.match(/^\s{0,3}[-*•]\s+(.*)$/);
    const ol = line.match(/^\s{0,3}\d+[.)]\s+(.*)$/);
    if (h) { flushPara(); flushList(); const n = h[1].length; html += `<h${n}>${renderInline(h[2])}</h${n}>`; continue; }
    if (ul) { flushPara(); if (list !== "ul") { flushList(); html += "<ul>"; list = "ul"; } html += `<li>${renderInline(ul[1])}</li>`; continue; }
    if (ol) { flushPara(); if (list !== "ol") { flushList(); html += "<ol>"; list = "ol"; } html += `<li>${renderInline(ol[1])}</li>`; continue; }
    if (!line.trim()) { flushPara(); flushList(); continue; }
    flushList();
    para.push(line);
  }
  flushPara(); flushList();
  return html;
}
function renderMarkdown(src) {
  const text = String(src || "");
  const parts = text.split("```");
  let html = "";
  for (let i = 0; i < parts.length; i++) {
    if (i % 2 === 1) {
      let block = parts[i];
      let lang = "";
      const nl = block.indexOf("\n");
      if (nl >= 0) {
        const first = block.slice(0, nl).trim();
        if (/^[\w+#.\-]{0,20}$/.test(first)) { lang = first; block = block.slice(nl + 1); }
      }
      const code = block.replace(/\n$/, "");
      html += `<div class="code"><div class="code-bar"><span>${esc(lang || "code")}</span><button type="button" data-copy>Copy</button></div><pre><code>${esc(code)}</code></pre></div>`;
    } else {
      html += renderBlocks(esc(parts[i]));
    }
  }
  return html;
}
function bindCopy(root) {
  root.querySelectorAll("[data-copy]").forEach((btn) => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", async () => {
      const codeEl = btn.closest(".code").querySelector("pre code");
      const text = codeEl ? codeEl.textContent : "";
      try { await navigator.clipboard.writeText(text); } catch (e) {
        const ta = document.createElement("textarea");
        ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
        document.body.appendChild(ta); ta.select();
        try { document.execCommand("copy"); } catch (_) {}
        ta.remove();
      }
      const old = btn.textContent; btn.textContent = "Copied ✓";
      setTimeout(() => { btn.textContent = old; }, 1300);
    });
  });
}

/* ------------------------------------------------------------------ info / link */
function applyInfo(info) {
  if (!info) return;
  const u = info.usage || {};
  $("#stat-mc").textContent = u.model_calls != null ? u.model_calls : 0;
  $("#stat-tc").textContent = u.tool_calls != null ? u.tool_calls : 0;
  const tok = $("#stat-tok");
  if (tok) tok.textContent = fmtCount(u.tokens || 0);
  if (info.chat_id) state.chatId = info.chat_id;
  if (info.url) state.chatUrl = info.url;
  const link = $("#btn-open-chat");
  const txt = $("#open-chat-text");
  if (state.chatUrl) {
    link.disabled = false;
    txt.textContent = short(state.chatUrl.replace(/^https?:\/\/(www\.)?/, ""), 34);
  } else {
    link.disabled = true;
    txt.textContent = "No chat yet";
  }
  if (info.model) state.model = info.model;
}

/* ------------------------------------------------------------------ preview + files */
function previewUrl(path) {
  if (!state.previewPort || !path) return "";
  const clean = String(path).split("/").map(encodeURIComponent).join("/");
  return `http://127.0.0.1:${state.previewPort}/${clean}?t=${Date.now()}`;
}
function setPreviewErrors(errs) {
  state.previewErrors = errs.slice(0, 20);
  const box = $("#preview-errors");
  if (!state.previewErrors.length) { box.classList.add("hidden"); box.innerHTML = ""; }
  else {
    box.classList.remove("hidden");
    box.innerHTML = `<b>${state.previewErrors.length} preview error(s)</b>\n` + state.previewErrors.map((e) => esc(e)).join("\n");
  }
  send({ cmd: "preview_errors", errors: state.previewErrors });
}
function clearPreviewErrors() { if (state.previewErrors.length) setPreviewErrors([]); }
function openPreview(path) {
  if (!state.previewPort) return;
  if (!path) {
    state.previewPath = "";
    $("#preview-frame").src = "about:blank";
    $("#preview-frame").classList.add("hidden");
    $("#preview-empty").classList.remove("hidden");
    $("#preview-path").textContent = "—";
    clearPreviewErrors();
    return;
  }
  state.previewPath = path;
  $("#preview-empty").classList.add("hidden");
  $("#preview-frame").classList.remove("hidden");
  $("#preview-frame").src = previewUrl(path);
  $("#preview-path").textContent = path;
  $("#preview-path").title = path;
  clearPreviewErrors();
  setRightTab("preview");
}
function reloadPreview() {
  if (!state.previewPath) return;
  $("#preview-frame").src = previewUrl(state.previewPath);
  clearPreviewErrors();
}
function pickDefaultPreview() {
  const flat = [];
  (function walk(n) { (n.children || []).forEach((c) => { if (c.type === "file") flat.push(c.path); else walk(c); }); })(state.tree || { children: [] });
  if (state.previewPath && flat.includes(state.previewPath)) return;
  const hit = flat.find((p) => p.toLowerCase() === "index.html") || flat.find((p) => p.toLowerCase().endsWith(".html"));
  if (hit) openPreview(hit);
  else if (state.previewPath && flat.includes(state.previewPath)) { /* keep */ }
  else openPreview("");
}
function setRightTab(tab) {
  state.rightTab = tab;
  $$("#right-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("#tab-preview").classList.toggle("active", tab === "preview");
  $("#tab-files").classList.toggle("active", tab === "files");
  if (tab === "files") send({ cmd: "list_files" });
}
function refreshFiles() { send({ cmd: "list_files" }); }

const FILE_ICONS = {
  html: `<svg viewBox="0 0 16 16"><path d="M3 2.2h10v11.6H3z"/><path d="M5.2 5.4l1.6 1.6-1.6 1.6M8.4 9h2.4"/></svg>`,
  css: `<svg viewBox="0 0 16 16"><path d="M3 2.2h10v11.6H3z"/><path d="M5 5.2h6l-.5 5.4-2.5.8-2.5-.8"/></svg>`,
  js: `<svg viewBox="0 0 16 16"><path d="M3 2.2h10v11.6H3z"/><path d="M9.2 5.4v4.4c0 .9-.6 1.4-1.5 1.4-.7 0-1.2-.3-1.5-.8"/></svg>`,
  img: `<svg viewBox="0 0 16 16"><rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="5.6" cy="6.4" r="1"/><path d="M2.6 11.4l3.4-3 2.4 2 1.8-1.6 3 2.8"/></svg>`,
  doc: `<svg viewBox="0 0 16 16"><path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3M6 8h4M6 10.4h4"/></svg>`,
  generic: `<svg viewBox="0 0 16 16"><path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3"/></svg>`,
};
function fileIcon(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  if (["html", "htm"].includes(ext)) return FILE_ICONS.html;
  if (ext === "css") return FILE_ICONS.css;
  if (["js", "mjs", "ts", "jsx", "tsx", "py", "json"].includes(ext)) return FILE_ICONS.js;
  if (["png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "avif"].includes(ext)) return FILE_ICONS.img;
  if (["md", "txt", "csv"].includes(ext)) return FILE_ICONS.doc;
  return FILE_ICONS.generic;
}
function insertIntoInput(paths) {
  const ta = $("#input");
  const add = paths.map((p) => `"${p}"`).join(" ");
  ta.value = (ta.value ? ta.value.replace(/\s+$/, "") + " " : "") + add + " ";
  autoGrow();
  ta.focus();
}
function renderTree() {
  const wrap = $("#file-tree");
  wrap.innerHTML = "";
  const tree = state.tree;
  const children = (tree && tree.children) || [];
  if (!children.length) { wrap.innerHTML = `<div class="ft-empty">This workspace is empty.<br>Let the agent create something.</div>`; return; }
  const addRows = (node, depth) => {
    const kids = (node.children || []).slice().sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : (a.type === "dir" ? -1 : 1)));
    for (const c of kids) {
      const row = document.createElement("div");
      const isDir = c.type === "dir";
      const open = isDir && !state.collapsed.has(c.path);
      row.className = "ft-row" + (isDir ? " dir" : "") + (open ? " open" : "") + (c.path === state.selFile ? " sel" : "");
      row.style.paddingLeft = (6 + depth * 13) + "px";
      row.title = c.path + (isDir ? "" : ` · ${fmtBytes(c.size)}\nDrag into the composer to attach its path`);
      if (isDir) {
        row.innerHTML = `<svg class="ft-caret" viewBox="0 0 16 16"><path d="M6 4l4 4-4 4"/></svg>${fileIcon("")}<span class="ft-name">${esc(c.name)}</span>`;
        row.addEventListener("click", () => {
          if (state.collapsed.has(c.path)) state.collapsed.delete(c.path); else state.collapsed.add(c.path);
          renderTree();
        });
      } else {
        row.innerHTML = `${fileIcon(c.name)}<span class="ft-name">${esc(c.name)}</span><span class="ft-size">${fmtBytes(c.size)}</span>`;
        row.draggable = true;
        row.addEventListener("dragstart", (e) => {
          e.dataTransfer.setData("text/plain", c.path);
          e.dataTransfer.effectAllowed = "copy";
        });
        row.addEventListener("click", () => {
          state.selFile = c.path;
          renderTree();
          openPreview(c.path);
        });
      }
      wrap.appendChild(row);
      if (isDir && open) addRows(c, depth + 1);
    }
  };
  addRows(tree || { children: [] }, 0);
}

/* preview error bridge from iframe */
window.addEventListener("message", (ev) => {
  const d = ev.data;
  if (!d || d.__geepsick !== "error") return;
  const msg = String(d.message || "").slice(0, 300);
  if (!msg) return;
  if (state.previewErrors.includes(msg)) return;
  setPreviewErrors([...state.previewErrors, msg]);
  setStatus(`Preview error: ${short(msg, 50)}`, "error");
});

/* ------------------------------------------------------------------ confirm modal */
function showConfirm(payload) {
  state.pendingConfirm = payload.id;
  $("#modal-cmd").textContent = payload.command || "";
  $("#modal").classList.remove("hidden");
  setTimeout(() => $("#modal-deny").focus(), 30);
}
function answerConfirm(ok) {
  const id = state.pendingConfirm;
  state.pendingConfirm = null;
  $("#modal").classList.add("hidden");
  if (id) send({ cmd: "confirm_response", id, ok });
}

function stopTask() {
  if (!state.busy) return;
  setStatus("Stopping…", "working");
  const btn = $("#btn-stop");
  if (btn) btn.disabled = true;
  const sl = $("#stop-label");
  if (sl) sl.textContent = "Stopping…";
  send({ cmd: "cancel" });
}
/* ------------------------------------------------------------------ run / stop */
function autoGrow() {
  const ta = $("#input");
  ta.style.height = "auto";
  ta.style.height = Math.min(ta.scrollHeight, 170) + "px";
}
function setMode(mode) {
  state.mode = mode === "build" ? "build" : "task";
  $$("#mode-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === state.mode));
  $("#run-label").textContent = state.mode === "build" ? "Start build" : "Run task";
  $("#mode-hint").textContent = state.mode === "build"
    ? "plan → approve → milestones → verify → second-model review"
    : "one shot — the agent works until the task is done";
}
function startRun(mode, text) {
  if (state.busy) return;
  if (!state.dir) { toast("error", "Choose a workspace folder first."); return; }
  state.busy = true;
  state.paused = false;
  state.justCancelled = false;
  setBusy(true);
  setStatus(mode === "task" ? "Sending to perplexity.ai…" : (mode === "build" ? "Planning the build…" : "Continuing the build…"), "working");
  const msg = { cmd: "run", task: text, dir: state.dir, model: state.model, auto_yes: state.autoYes, mode };
  if (mode === "task" && opt("attachments") && state.attachments.length) {
    msg.attachments = state.attachments.map((a) => a.path);
    state.attachments = [];
    renderAttachStrip();
  }
  send(msg);
}
function renderAttachStrip() {
  const strip = $("#attach-strip");
  if (!strip) return;
  const list = state.attachments || [];
  strip.classList.toggle("hidden", !list.length);
  strip.innerHTML = "";
  list.forEach((a, i) => {
    const chip = document.createElement("span");
    chip.className = "attach-chip";
    chip.title = a.path;
    chip.innerHTML = `<span class="ac-name">${esc(baseName(a.path))}</span><button type="button" class="link-btn" data-i="${i}" title="Remove attachment">✕</button>`;
    strip.appendChild(chip);
  });
}
function addAttachments(paths) {
  const list = state.attachments || (state.attachments = []);
  const have = new Set(list.map((a) => a.path));
  let added = 0;
  for (const p of paths || []) {
    const path = String(p || "").trim();
    if (!path || have.has(path)) continue;
    have.add(path);
    list.push({ path });
    added++;
  }
  renderAttachStrip();
  return added;
}
function steerNow() {
  if (!opt("steer")) { toast("warn", "Live steering is off — turn it on in Settings."); return; }
  if (!state.busy) return;
  const ta = $("#input");
  const text = ta.value.trim();
  if (!text) { toast("warn", "Type a note to steer the agent with."); ta.focus(); return; }
  send({ cmd: "steer", text });
  ta.value = "";
  autoGrow();
  appendNote(`Steering queued — it applies at the next step: “${short(text, 160)}”`, "warn");
}
function runTask() {
  if (state.busy) { steerNow(); return; }
  const ta = $("#input");
  let text = ta.value.trim();
  if (!text) { toast("warn", "Type a task first."); ta.focus(); return; }
  let mode = state.mode;
  if (/^\/build\s+/i.test(text)) { mode = "build"; text = text.replace(/^\/build\s+/i, ""); }
  else if (/^\/task\s+/i.test(text)) { mode = "task"; text = text.replace(/^\/task\s+/i, ""); }
  else if (/^\/continue\s*$/i.test(text)) { ta.value = ""; autoGrow(); startRun("continue_build", ""); return; }
  if (!state.models.length && !state.initDone) { toast("warn", "Still loading — one moment."); return; }
  if (mode === "build") state.build = null;
  appendUser(text, new Date().toISOString());
  ta.value = ""; autoGrow();
  startRun(mode, text);
}

/* ------------------------------------------------------------------ build events */
function handleBuild(kind, p) {
  switch (kind) {
    case "phase": {
      const label = p.label || "";
      if (p.phase === "idle") { setStatus("Ready", state.busy ? "working" : "idle"); break; }
      setStatus(label, "working");
      if (p.phase === "planning") { updateBuildPill(); }
      break;
    }
    case "plan": {
      state.build = { title: p.title, spec: p.spec, milestones: p.milestones || [], done: false, current: -1 };
      if (p.added) appendNote(`Reviewer added ${p.added} — fixing the findings.`, "warn");
      state.awaitingApproval = !state.autoYes && !(state.build.milestones || []).some((m) => m.done) && state.busy;
      renderPlanCard();
      if (state.awaitingApproval) setStatus("Plan ready — approve it to start building.", "working");
      break;
    }
    case "milestone_start": {
      if (state.build) {
        state.build.milestones = p.milestones || state.build.milestones;
        state.build.current = p.index;
        renderPlanCard();
      }
      break;
    }
    case "milestone_end": {
      if (state.build) {
        state.build.milestones = p.milestones || state.build.milestones;
        state.build.current = -1;
        if (!p.ok && p.milestone) p.milestone.failed = true;
        renderPlanCard();
      }
      const m = p.milestone || {};
      if (p.ok) appendNote(`${m.id || ""} done — ${m.title || ""} (${p.changed} file(s) changed)`, "good");
      else appendNote(`${m.id || ""} incomplete — ${m.title || ""}: ${m.note || (p.errors && p.errors.length ? p.errors.length + " preview error(s)" : "not finished")}`, "error");
      break;
    }
    case "checkpoint": {
      break;
    }
    case "review": {
      if (p.clean) appendNote(`Reviewer (${modelLabel(p.model)}) found no issues.`, "good");
      else {
        appendNote(`Reviewer (${modelLabel(p.model)}) found ${p.issues.length} issue(s):`, "warn");
        (p.issues || []).slice(0, 8).forEach((ln) => appendNote(short(ln.replace(/^[-*]\s*/, ""), 220), "warn"));
      }
      break;
    }
    case "build_done": {
      state.awaitingApproval = false;
      setBusy(false);
      const b = state.build;
      if (p.answered) {
        setStatus("Ready", "idle");
      } else if (p.adjusted) {
        if (p.ok) {
          setStatus("Done — project updated.", "idle");
          notifyDone(true);
        } else {
          setStatus("Change stopped: " + short(p.reason || "incomplete", 60), "error");
          appendNote("Change stopped: " + (p.reason || "incomplete"), "error");
        }
      } else if (p.ok) {
        setStatus(`Build finished — ${p.done}/${p.total} milestones done.`, "idle");
        toast("ok", `Build finished: ${p.title || "project"}`);
        appendNote(`Build complete — ${p.done}/${p.total} milestones, checked and reviewed.`, "good");
        notifyDone(true);
      } else if (p.rejected) {
        setStatus("Plan rejected.", "idle");
        toast("warn", "Plan rejected — edit your request and start a new build.");
      } else if (p.reason === "cancelled") {
        setStatus("Stopped.", "idle");
        appendNote("Build stopped by you. State is in .geepsick/ — press Continue build to resume.", "warn");
      } else {
        setStatus("Build stopped: " + short(p.reason || "incomplete", 60), "error");
        toast("error", "Build: " + (p.reason || "incomplete"));
        appendNote("Build stopped: " + (p.reason || "incomplete"), "error");
      }
      if (b) renderPlanCard();
      updateBuildPill();
      refreshFiles();
      reloadPreview();
      send({ cmd: "list_chats" });
      break;
    }
    default:
      break;
  }
}

/* ------------------------------------------------------------------ backend events */
function handleEvent(ev) {
  switch (ev.ev) {
    case "init": {
      state.initDone = true;
      state.provider = ev.provider === "deepseek" ? "deepseek" : "perplexity";
      state.options = ev.options || {};
      state.paused = false;
      state.attachments = [];
      state.models = ev.models || [];
      state.model = ev.model || "";
      state.fallback = ev.fallback || [];
      state.dir = ev.dir || "";
      state.autoYes = !!ev.auto_yes;
      state.user = ev.user || "";
      state.previewPort = ev.preview_port || 0;
      state.chats = ev.chats || [];
      state.build = ev.build ? { ...ev.build, current: -1 } : null;
      $("#dir-path").textContent = state.dir || "—";
      $("#dir-path").title = state.dir || "";
      $("#chk-auto").checked = state.autoYes;
      updateProviderUI();
      updateModelUI();
      renderFallbackDatalist();
      renderAttachStrip();
      applyOptionsUI();
      renderChats();
      welcome(false);
      if (ev.build) { renderPlanCard(); appendNote("A previous build plan was found in .geepsick/ — press Continue build to resume.", "warn"); }
      refreshFiles();
      if (ev.auth) state.auth = normAuth(ev.auth);
      else if (ev.error !== undefined) state.auth[state.provider] = { ok: !ev.error, user: ev.user || "", error: ev.error || "", checked: true };
      if (ev.ext) setExtState(ev.ext);
      if (ev.fallback_to_deepseek) {
        toast("warn", "Perplexity cookie expired — switched to DeepSeek", 5200);
        appendNote("Perplexity session expired — running on DeepSeek. Paste a fresh Perplexity cookie any time from the key button in the sidebar.", "warn");
      }
      if (ev.error) {
        appendNote(ev.error, "error");
        setStatus("Session missing or expired", "error");
      } else if (ev.fallback_to_deepseek) {
        setStatus("Ready (DeepSeek fallback)", "idle");
      } else {
        setStatus("Ready", "idle");
      }
      // cookie check: any dead session (or a dead primary) brings up the paste popup
      updateAuthBadge();
      updateHealth();
      if (state.authOpen) renderAuth();
      else if (!state.auth.perplexity.ok || !state.auth[state.provider].ok) {
        openAuthModal(!state.auth.perplexity.ok ? "perplexity" : state.provider);
      }
      break;
    }
    case "models":
      state.models = ev.models || [];
      if (ev.model) state.model = ev.model;
      if (ev.fallback) state.fallback = ev.fallback;
      if (ev.provider) { state.provider = ev.provider; updateProviderUI(); }
      renderFallbackDatalist();
      updateModelUI();
      if (state.pickerOpen) renderModelList($("#model-search").value);
      toast("ok", `${state.models.length} chat models loaded`);
      break;
    case "provider":
      state.provider = ev.provider === "deepseek" ? "deepseek" : "perplexity";
      state.models = ev.models || [];
      state.model = ev.model || "";
      state.fallback = ev.fallback || [];
      state.user = ev.user || state.user;
      updateProviderUI();
      updateModelUI();
      if (state.pickerOpen) { renderModelList(""); $("#model-search").value = ""; }
      $(".tb-chip").textContent = providerHost(state.provider);
      if (ev.error) {
        state.auth[state.provider] = { ok: false, user: "", error: ev.error, checked: true };
        setStatus(providerLabel(state.provider) + " session issue", "error");
        appendNote(ev.error, "error");
        openAuthModal(state.provider === "deepseek" ? "deepseek" : "perplexity");
      } else {
        state.auth[state.provider] = { ok: true, user: ev.user || state.user || "", error: "", checked: true };
        if (state.quietProvider === state.provider) state.quietProvider = "";
        else toast("ok", `Switched to ${providerLabel(state.provider)}`);
        if (state.authOpen && !state.authManual) closeAuthModal();
      }
      updateAuthBadge();
      updateHealth();
      break;
    case "model":
      state.model = ev.model; updateModelUI(); break;
    case "fallback":
      state.fallback = ev.fallback || []; renderFallbackText(); break;
    case "dir":
      state.dir = ev.dir;
      state.previewPort = ev.preview_port || state.previewPort;
      state.build = ev.build ? { ...ev.build, current: -1 } : null;
      state.previewPath = "";
      $("#dir-path").textContent = state.dir || "—";
      $("#dir-path").title = state.dir || "";
      clearPreviewErrors();
      if (state.build) { welcome(false); renderPlanCard(); } else if (!$("#transcript").querySelector(".msg")) { welcome(false); }
      refreshFiles();
      break;
    case "folder":
      if (ev.path) toast("ok", "Workspace changed");
      break;
    case "auto":
      state.autoYes = !!ev.auto_yes; $("#chk-auto").checked = state.autoYes; break;
    case "files":
      state.tree = ev.tree;
      renderTree();
      pickDefaultPreview();
      break;
    case "files_dirty":
      scheduleRefresh();
      break;
    case "imported":
      if (ev.paths && ev.paths.length) {
        if (opt("attachments")) {
          const n = addAttachments(ev.paths);
          toast("ok", n ? `Attached ${n} file(s) — they upload with your next task` : "Already attached");
        } else {
          insertIntoInput(ev.paths);
          toast("ok", `Attached ${ev.paths.length} file(s)`);
        }
        scheduleRefresh();
      }
      break;
    case "chats":
      state.chats = ev.chats || []; renderChats(); break;
    case "new_chat":
      state.chatUrl = "";
      state.chatId = (ev.info && ev.info.chat_id) || "";
      state.build = null;
      state.awaitingApproval = false;
      state.paused = false;
      state.attachments = [];
      renderAttachStrip();
      if (state.chatQuery) clearChatSearch();
      applyInfo(ev.info || { usage: { model_calls: 0, tool_calls: 0 }, url: "" });
      welcome(false);
      updatePauseUI();
      updateSidePlan();
      setStatus("New chat ready — next task opens a fresh thread on " + providerHost(state.provider), "idle");
      $("#input").focus();
      break;
    case "resumed": {
      state.dir = ev.dir || state.dir;
      state.previewPort = ev.preview_port || state.previewPort;
      state.model = ev.model || state.model;
      if (ev.provider) state.provider = ev.provider === "deepseek" ? "deepseek" : "perplexity";
      if (Array.isArray(ev.models)) state.models = ev.models;
      if (Array.isArray(ev.fallback)) state.fallback = ev.fallback;
      if (ev.options) state.options = ev.options;
      state.paused = false;
      state.attachments = [];
      renderAttachStrip();
      state.build = ev.build ? { ...ev.build, current: -1 } : null;
      state.chatId = (ev.info && ev.info.chat_id) || "";
      state.chatUrl = (ev.info && ev.info.url) || "";
      $("#dir-path").textContent = state.dir; $("#dir-path").title = state.dir;
      updateProviderUI();
      updateModelUI();
      if (state.chatQuery) clearChatSearch();
      applyOptionsUI();
      if (Array.isArray(ev.messages) && ev.messages.length) renderTranscript(ev.messages, ev.focus_index == null ? -1 : Number(ev.focus_index));
      else welcome(true);
      applyInfo(ev.info || {});
      if (state.build) renderPlanCard();
      refreshFiles();
      renderChats();
      setStatus("Resumed chat — type a follow-up task", "idle");
      $("#input").focus();
      break;
    }
    case "run_started":
      setBusy(true); setStatus("Sending to " + providerHost(state.provider) + "…", "working");
      applyInfo(ev.info || {});
      if (ev.info && ev.info.chat_id) { state.chatId = ev.info.chat_id; renderChats(); }
      break;
    case "toast":
      toast(ev.kind || "warn", ev.message || ""); break;
    case "auth":
      state.auth = normAuth(ev.auth);
      if (ev.provider === "deepseek" || ev.provider === "perplexity") {
        if (state.auth[ev.provider].ok && state.auth[ev.provider].user) state.user = state.auth[ev.provider].user;
      }
      if (ev.ext) setExtState(ev.ext);
      if (ev.api) setApiState(ev.api);
      if (state.authOpen) renderAuth();
      updateAuthBadge();
      updateHealth();
      renderExtSettings();
      break;
    case "api": {
      setApiState(ev.api || {});
      const a = state.api;
      if (a.error) toast("error", `Local API: ${a.error}`, 6000);
      else toast(a.enabled ? "ok" : "info", a.enabled ? `Local API on · ${a.base_url}` : "Local API off");
      break;
    }
    case "auth_sync": {
      const prov = ev.provider === "deepseek" ? "deepseek" : "perplexity";
      if (ev.ok) {
        state.auth[prov] = { ok: true, user: ev.user || "", error: "", checked: true };
        if (ev.user) state.user = ev.user;
        toast("ok", `Synced ${providerLabel(prov)} from your browser${ev.user ? " · " + ev.user : ""}`, 4200);
        if (state.authOpen) renderAuth();
      } else {
        state.auth[prov] = { ok: false, user: "", error: ev.error || "rejected", checked: true };
        toast("warn", `Browser sync: ${providerLabel(prov)} session rejected — ${short(ev.error || "expired", 70)}`, 6000);
      }
      updateAuthBadge();
      updateHealth();
      break;
    }
    case "cookie_result": {
      state.authBusy = false;
      const prov = ev.provider === "deepseek" ? "deepseek" : "perplexity";
      if (ev.ok) {
        state.auth[prov] = { ok: true, user: ev.user || "", error: "", checked: true };
        state.authError = "";
        $("#auth-input").value = "";
        toast("ok", `${providerLabel(prov)} connected${ev.user ? " · " + ev.user : ""}`);
        if (prov === "deepseek" && state.provider !== "deepseek") { state.quietProvider = "deepseek"; send({ cmd: "set_provider", provider: "deepseek" }); }
        if (prov === "perplexity" && state.provider !== "perplexity") { state.quietProvider = "perplexity"; send({ cmd: "set_provider", provider: "perplexity" }); }
        if (state.auth[state.provider].ok) closeAuthModal(); else renderAuth();
        send({ cmd: "list_models" });
      } else {
        state.auth[prov] = { ok: false, user: "", error: ev.error || "rejected", checked: true };
        state.authError = ev.error || "That cookie was rejected.";
        renderAuth();
        $("#auth-input").focus();
      }
      updateAuthBadge();
      updateHealth();
      break;
    }
    case "options":
      state.options = ev.options || {};
      applyOptionsUI();
      break;
    case "health": {
      const a = normAuth(ev.auth || {});
      state.auth = a;
      updateAuthBadge();
      updateHealth();
      if (state.authOpen) renderAuth();
      const okText = (prov) => (a[prov] && a[prov].ok ? "✓" : "✗");
      toast(a[state.provider] && a[state.provider].ok ? "ok" : "warn", `Health — Perplexity ${okText("perplexity")} · DeepSeek ${okText("deepseek")}`, 3600);
      if (!(a[state.provider] && a[state.provider].ok) && (a[state.provider] && a[state.provider].checked)) openAuthModal(state.provider === "deepseek" ? "deepseek" : "perplexity", true);
      break;
    }
    case "profiles": {
      state.profiles = Array.isArray(ev.profiles) ? ev.profiles : [];
      state.profilesActive = ev.active || "default";
      renderProfiles();
      break;
    }
    case "shared":
      if (ev.url) copyText(ev.url, "Share link");
      break;
    case "exported":
      if (ev.path) toast("ok", `Exported ${String(ev.format || "").toUpperCase()} → ${ev.path}`);
      refreshFiles();
      break;
    case "artifact_saved":
      if (ev.path) toast("ok", `Saved ${ev.name || baseName(ev.path)} (${fmtBytes(ev.size || 0)})`);
      refreshFiles();
      if (ev.path && /\.(html?|svg)$/i.test(ev.path)) openPreview(ev.path);
      break;
    case "search_results": {
      const a = String(ev.query || "").trim().toLowerCase();
      const b = String(state.chatQuery || "").trim().toLowerCase();
      if (a !== b) break; // stale reply for an older query
      state.searchResults = Array.isArray(ev.results) ? ev.results : [];
      renderChats();
      break;
    }
    case "rewound":
      if (ev.chat_id) state.chatId = ev.chat_id;
      if (Array.isArray(ev.messages)) renderTranscript(ev.messages);
      else welcome(false);
      refreshFiles();
      reloadPreview();
      refreshChatsSoon();
      break;
    case "checkpoints": {
      const items = Array.isArray(ev.checkpoints) ? ev.checkpoints : [];
      if (!items.length) {
        toast("info", ev.enabled === false ? "Checkpoints & rewind are off in Settings." : "No file checkpoints in this chat yet.");
      } else {
        const last = items[items.length - 1] || {};
        toast("info", `${items.length} checkpoint(s) in this chat · latest: ${last.tool || "write"} ${last.path || ""}`.trim(), 4200);
      }
      break;
    }
    case "sync_result":
      if (ev.ok) {
        if (ev.chat_id && ev.chat_id === state.chatId && Array.isArray(ev.messages)) renderTranscript(ev.messages);
        refreshChatsSoon();
      }
      break;
    case "paused":
      state.paused = !!ev.paused && state.busy;
      updatePauseUI();
      updateSidePlan();
      if (state.busy) setStatus(state.paused ? "Paused — press Resume to continue" : "Running…", state.paused ? "idle" : "working");
      break;
    case "steer_queued":
      break; // steerNow() already appended the note locally
    case "run_mode":
      if (ev.mode === "answer") setStatus("Answering from the project context…", "working");
      break;
    case "ext":
      setExtState(ev.ext || ev);
      break;
    case "backend_exit":
      setBusy(false);
      setStatus("Backend stopped", "error");
      toast("error", "The Python bridge exited. Restart the app.", 9000);
      break;
    case "agent":
      handleAgent(ev.kind, ev.payload || {}); break;
    case "build":
      handleBuild(ev.kind, ev.payload || {}); break;
    default:
      break;
  }
}

function handleAgent(kind, p) {
  switch (kind) {
    case "progress": {
      if (p.clear) { setStatus("Reading the model's reply…", "working"); removeStream(); }
      else {
        const txt = String(p.text || "");
        if (txt) {
          updateStream(txt);
          setStatus("Model is replying…", "working");
        }
      }
      break;
    }
    case "tool_start":
      removeStream();
      setStatus(`Running ${p.name}…`, "working");
      appendTool(p.name, p.preview || "");
      break;
    case "tool_result":
      finishTool(p);
      break;
    case "tool_retried": {
      removeStream();
      appendTool(p.name || "tool", p.preview || "");
      finishTool(Object.assign({}, p, { preview: p.preview || "" }));
      setStatus(`Retried ${p.name || "tool"}${p.error ? " — failed again" : " — ok"}`, p.error ? "error" : "working");
      break;
    }
    case "steer_applied":
      appendNote(`Steering applied — the agent picked up your note: “${short(String(p.text || ""), 140)}”`, "good");
      break;
    case "files_changed":
      scheduleRefresh();
      break;
    case "parse_error":
      removeStream();
      appendNote("The model sent a malformed tool block — asking it to retry.", "warn");
      break;
    case "nudge":
      removeStream();
      appendNote("The model answered without using its tools — nudging it back to the tool protocol…", "warn");
      break;
    case "model_switch":
      appendNote(`Model fallback: ${modelLabel(p.from)} → ${modelLabel(p.to)} (${short(p.reason || "", 80)})`, "warn");
      toast("warn", `Switched to ${modelLabel(p.to)}`);
      state.model = p.to; updateModelUI();
      break;
    case "cancelled":
      removeStream();
      state.justCancelled = true;
      appendNote("Stopped by you.", "warn");
      break;
    case "stopped":
      removeStream();
      appendNote(p.message || "Stopped (step limit reached).", "warn");
      break;
    case "error":
      removeStream();
      appendNote(String(p.message || "Unknown error"), "error");
      setStatus("Error: " + short(p.message || "", 70), "error");
      toast("error", String(p.message || "Error"));
      break;
    case "attachments_uploaded": {
      const names = Array.isArray(p.names) ? p.names : [];
      appendNote(`Uploaded ${names.length || "your"} attachment(s)${p.provider ? " to " + providerLabel(p.provider) : ""}${names.length ? ": " + short(names.join(", "), 120) : ""}`, "good");
      break;
    }
    case "final":
      removeStream();
      appendAssistant(p.text || "", p.files || []);
      break;
    case "chat":
      applyInfo(p);
      refreshChatsSoon();
      break;
    case "confirm":
      showConfirm(p);
      break;
    case "confirm_closed":
      if (state.pendingConfirm && p.id === state.pendingConfirm) {
        state.pendingConfirm = null;
        $("#modal").classList.add("hidden");
      }
      break;
    case "done": {
      removeStream();
      if (state.build && state.busy) break; // build runs emit their own build_done
      setBusy(false);
      state.paused = false;
      updatePauseUI();
      if (Array.isArray(p.messages) && p.messages.length) renderTranscript(p.messages);
      else updateSidePlan();
      if (p.info) applyInfo(p.info);
      if (p.error) {
        appendNote(p.error, "error");
        setStatus("Error: " + short(p.error, 60), "error");
      } else if (p.answer != null) {
        setStatus("Done — type a follow-up, or press New chat for a fresh thread.", "idle");
        notifyDone(true);
      } else {
        if (!state.justCancelled) appendNote("Stopped.", "warn");
        setStatus("Stopped.", "idle");
      }
      state.justCancelled = false;
      refreshFiles();
      scheduleRefresh();
      refreshChatsSoon();
      $("#input").focus();
      break;
    }
    default:
      break;
  }
}

/* ------------------------------------------------------------------ refresh scheduling */
let refreshTimer = null;
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    send({ cmd: "list_files" });
    if (state.previewPath) reloadPreview();
    refreshChatsSoon();
  }, 350);
}
let chatsTimer = null;
function refreshChatsSoon() {
  if (chatsTimer) return;
  chatsTimer = setTimeout(() => { chatsTimer = null; send({ cmd: "list_chats" }); }, 500);
}

/* ------------------------------------------------------------------ rename modal */
function openRename(id, title) {
  state.renameId = id || "";
  state.renameOpen = true;
  const inp = $("#rename-input");
  inp.value = title || "";
  $("#rename-modal").classList.remove("hidden");
  setTimeout(() => { inp.focus(); inp.select(); }, 30);
}
function closeRename() {
  state.renameOpen = false;
  state.renameId = "";
  $("#rename-modal").classList.add("hidden");
}
function saveRename() {
  const id = state.renameId;
  const title = ($("#rename-input").value || "").trim();
  if (!title) { toast("warn", "Type a title first."); $("#rename-input").focus(); return; }
  if (id) send({ cmd: "rename_chat", id, title });
  closeRename();
}
function clearChatSearch() {
  state.chatQuery = "";
  state.searchResults = null;
  const inp = $("#chat-search");
  if (inp) inp.value = "";
  const clr = $("#chat-search-clear");
  if (clr) clr.classList.add("hidden");
  renderChats();
}

/* ------------------------------------------------------------------ command palette */
function paletteCommands() {
  const cmds = [];
  const add = (label, hint, run) => cmds.push({ label, hint: hint || "", run });
  const needIdle = (fn) => () => { if (state.busy) { toast("warn", "Busy — stop the current task first."); return; } fn(); };
  const needChat = (fn) => needIdle(() => { if (!state.chatId) { toast("warn", "No chat open yet — send a task first."); return; } fn(); });
  add("New chat", "fresh thread", needIdle(() => send({ cmd: "new_chat" })));
  add("Resume last chat", "pick up where you left off", needIdle(() => send({ cmd: "resume_last" })));
  add("Switch model…", "open the model picker", openPicker);
  if (state.provider !== "perplexity") add("Provider: Perplexity", "claudefable52 · web session", needIdle(() => send({ cmd: "set_provider", provider: "perplexity" })));
  if (state.provider !== "deepseek") add("Provider: DeepSeek", "chat.deepseek.com", needIdle(() => send({ cmd: "set_provider", provider: "deepseek" })));
  add(state.autoYes ? "Turn off auto-approve" : "Turn on auto-approve", "skip confirm modals", () => {
    state.autoYes = !state.autoYes;
    $("#chk-auto").checked = state.autoYes;
    send({ cmd: "set_auto", auto_yes: state.autoYes });
  });
  add("Sessions & cookies", "paste or re-check providers", () => openAuthModal(state.provider === "deepseek" ? "deepseek" : "perplexity", true));
  add("Settings & feature toggles", "everything on one screen", openSettings);
  add("Re-check provider health", "live verify Perplexity + DeepSeek", requestHealth);
  add("Toggle sidebar", "chats & history", () => togglePanel("left"));
  add("Toggle preview panel", "preview & files", () => togglePanel("right"));
  if (state.busy) {
    add(state.paused ? "Resume agent" : "Pause agent", "between steps", () => send({ cmd: "pause", paused: !state.paused }));
    add("Stop task", "cancel the run", () => stopTask());
  }
  if (opt("export")) {
    add("Export chat — Markdown", "save .md into workspace/exports", needChat(() => send({ cmd: "export_chat", format: "md", chat_id: state.chatId })));
    add("Export chat — JSON", "save .json into workspace/exports", needChat(() => send({ cmd: "export_chat", format: "json", chat_id: state.chatId })));
  }
  if (opt("share")) add("Share chat link", "copy a read-only link", needChat(() => send({ cmd: "share_chat", chat_id: state.chatId })));
  if (opt("sync_history")) add("Sync history from provider", "pull messages from the web chat", needChat(() => send({ cmd: "sync_history", chat_id: state.chatId })));
  if (opt("checkpoints")) add("List file checkpoints", "snapshots kept for this chat", needChat(() => send({ cmd: "checkpoints_list", chat_id: state.chatId })));
  if (opt("search")) add("Search chats", "find chats & messages", () => {
    if (!panelOpen("left")) togglePanel("left");
    setTimeout(() => { const i = $("#chat-search"); if (i) i.focus(); }, 60);
  });
  add("Reload preview", "refresh the right-hand iframe", reloadPreview);
  const cur = state.chats.find((c) => c.id && c.id === state.chatId);
  if (cur) add(cur.pinned ? "Unpin current chat" : "Pin current chat", cur.title || "", () => send({ cmd: "pin_chat", id: cur.id, pinned: !cur.pinned }));
  for (const [key, label] of OPTION_DEFS) {
    const on = opt(key);
    add((on ? "Turn off: " : "Turn on: ") + label, "feature toggle", () => { setOptions({ [key]: !on }); toast("info", `${label} ${on ? "off" : "on"}`); });
  }
  for (const c of state.chats.slice(0, 24)) {
    if (!c || !c.id) continue;
    add("Open chat: " + (c.title || "untitled"), relTime(c.updated), needIdle(() => send({ cmd: "open_chat", id: c.id })));
  }
  return cmds;
}
function paletteFilter(q) {
  const tokens = String(q || "").toLowerCase().split(/\s+/).filter(Boolean);
  const scored = [];
  for (const c of paletteCommands()) {
    const hay = (c.label + " " + c.hint).toLowerCase();
    if (!tokens.every((t) => hay.includes(t))) continue;
    let score = 0;
    const first = tokens[0] || "";
    if (c.label.toLowerCase().startsWith(first)) score += 10;
    if (first && c.label.toLowerCase().includes(first)) score += 4;
    scored.push({ c, score });
  }
  scored.sort((a, b) => b.score - a.score);
  return scored.slice(0, 60).map((s) => s.c);
}
function renderPalette(q) {
  state.paletteItems = paletteFilter(q);
  if (state.paletteIdx >= state.paletteItems.length) state.paletteIdx = 0;
  const list = $("#palette-list");
  if (!state.paletteItems.length) {
    list.innerHTML = `<div class="palette-empty">No matching commands.</div>`;
    return;
  }
  list.innerHTML = "";
  state.paletteItems.forEach((c, i) => {
    const el = document.createElement("div");
    el.className = "palette-item" + (i === state.paletteIdx ? " sel" : "");
    el.dataset.i = String(i);
    el.innerHTML = `<span class="pal-label">${esc(c.label)}</span><span class="pal-hint">${esc(c.hint)}</span>`;
    el.addEventListener("mouseenter", () => {
      if (state.paletteIdx === i) return;
      state.paletteIdx = i;
      paintPaletteSel();
    });
    el.addEventListener("click", () => runPaletteItem(i));
    list.appendChild(el);
  });
}
function paintPaletteSel() {
  $$("#palette-list .palette-item").forEach((el, i) => {
    el.classList.toggle("sel", i === state.paletteIdx);
    if (i === state.paletteIdx && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
  });
}
function movePalette(d) {
  const n = state.paletteItems.length;
  if (!n) return;
  state.paletteIdx = (state.paletteIdx + d + n) % n;
  paintPaletteSel();
}
function closePalette() {
  state.paletteOpen = false;
  $("#palette-modal").classList.add("hidden");
}
function runPaletteItem(i) {
  const cmd = state.paletteItems[i];
  closePalette();
  if (cmd && typeof cmd.run === "function") setTimeout(cmd.run, 0);
}
function runPaletteSel() { runPaletteItem(state.paletteIdx); }
function openPalette() {
  if (!opt("palette")) { toast("warn", "Command palette is off — turn it on in Settings."); return; }
  state.paletteOpen = true;
  state.paletteIdx = 0;
  const inp = $("#palette-input");
  inp.value = "";
  $("#palette-modal").classList.remove("hidden");
  renderPalette("");
  setTimeout(() => inp.focus(), 30);
}

/* ------------------------------------------------------------------ wiring */
function bindUI() {
  const w = getWin();
  if (w) {
    $("#btn-min").addEventListener("click", () => w.minimize());
    $("#btn-max").addEventListener("click", () => w.toggleMaximize());
    $("#btn-close").addEventListener("click", () => w.close());
  }
  $(".titlebar").addEventListener("dblclick", (e) => { if (!e.target.closest(".win-btn") && w) w.toggleMaximize(); });

  // provider tabs inside the model popover
  $$("#provider-seg .seg-btn").forEach((b) => b.addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.busy || b.dataset.provider === state.provider) return;
    send({ cmd: "set_provider", provider: b.dataset.provider });
  }));

  // model picker
  $("#model-btn").addEventListener("click", (e) => { e.stopPropagation(); if (state.pickerOpen) closePicker(); else openPicker(); });
  $("#model-search").addEventListener("input", (e) => renderModelList(e.target.value));
  $("#model-search").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closePicker(); $("#model-btn").focus(); }
    if (e.key === "Enter") { const first = $("#model-list .model-row"); if (first) first.click(); }
    if (e.key === "ArrowDown") { const first = $("#model-list .model-row"); if (first) { e.preventDefault(); first.focus(); } }
  });
  $("#model-list").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closePicker(); $("#model-btn").focus(); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const rows = $$("#model-list .model-row");
    if (!rows.length) return;
    const cur = rows.indexOf(document.activeElement);
    e.preventDefault();
    const next = e.key === "ArrowDown" ? Math.min(rows.length - 1, cur + 1) : Math.max(0, cur - 1);
    rows[next].focus();
  });
  $("#model-refresh").addEventListener("click", () => send({ cmd: "list_models", refresh: true }));
  document.addEventListener("click", (e) => { if (state.pickerOpen && !e.target.closest(".model-wrap")) closePicker(); });
  window.addEventListener("resize", () => { if (state.pickerOpen) positionPicker(); });

  // settings / fallback
  $("#btn-settings").addEventListener("click", openSettings);
  $("#fallback-btn").addEventListener("click", openSettings);

  // auth / cookies popup
  $("#btn-auth").addEventListener("click", () => openAuthModal(state.provider === "deepseek" ? "deepseek" : "perplexity", true));
  $$("#auth-tabs .seg-btn").forEach((b) => b.addEventListener("click", () => setAuthMode(b.dataset.mode)));
  $("#auth-verify").addEventListener("click", submitCookie);
  $("#auth-use-ds").addEventListener("click", useDeepSeekInstead);
  $("#auth-close").addEventListener("click", closeAuthModal);
  $("#auth-input").addEventListener("input", () => { if (state.authError) { state.authError = ""; $("#auth-error").classList.add("hidden"); } });
  $("#auth-input").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submitCookie(); } });
  $("#auth-modal").addEventListener("click", (e) => { if (e.target.id === "auth-modal") closeAuthModal(); });
  $("#fallback-add-btn").addEventListener("click", addFallbackFromInput);
  $("#fallback-add-input").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addFallbackFromInput(); } });
  $("#api-enabled").addEventListener("change", applyApi);
  $("#api-port").addEventListener("change", applyApi);
  $("#api-copy").addEventListener("click", () => copyText(state.api.key || "", "API key"));
  $("#api-copy-url").addEventListener("click", () => copyText(state.api.base_url || `http://127.0.0.1:${state.api.port}/v1`, "Base URL"));
  $("#api-regen").addEventListener("click", () => send({ cmd: "regen_api_key" }));
  $("#settings-save").addEventListener("click", saveSettings);
  $("#settings-cancel").addEventListener("click", closeSettings);
  $("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") closeSettings(); });

  // feature toggles
  $("#options-list").addEventListener("change", (e) => {
    const chk = e.target.closest(".opt-chk");
    if (!chk || !chk.dataset.opt) return;
    setOptions({ [chk.dataset.opt]: !!chk.checked });
  });
  $("#options-all-on").addEventListener("click", () => {
    const patch = {};
    for (const [key] of OPTION_DEFS) patch[key] = true;
    setOptions(patch);
    toast("ok", "All features on");
  });
  $("#options-all-off").addEventListener("click", () => {
    const patch = {};
    for (const [key] of OPTION_DEFS) patch[key] = false;
    setOptions(patch);
    toast("info", "All optional features off");
  });

  // profiles
  $("#profile-save").addEventListener("click", saveProfile);
  $("#profile-name").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveProfile(); } });

  // extension sync + health dots
  $("#btn-ext-sync").addEventListener("click", () => send({ cmd: "request_ext_sync" }));
  $("#ext-sync-btn").addEventListener("click", () => send({ cmd: "request_ext_sync" }));
  $$("#tb-health .h-dot").forEach((d) => d.addEventListener("click", () => requestHealth()));

  // workspace / actions
  $("#dir-btn").addEventListener("click", () => { if (!state.busy) send({ cmd: "pick_folder" }); });
  $("#btn-new").addEventListener("click", () => { if (!state.busy) send({ cmd: "new_chat" }); });
  $("#btn-resume").addEventListener("click", () => { if (!state.busy) send({ cmd: "resume_last" }); });
  $("#chk-auto").addEventListener("change", (e) => { state.autoYes = e.target.checked; send({ cmd: "set_auto", auto_yes: state.autoYes }); if (state.awaitingApproval && state.autoYes) { state.awaitingApproval = false; renderPlanActions(); } });
  $("#chats-refresh").addEventListener("click", () => send({ cmd: "list_chats" }));
  $("#btn-open-chat").addEventListener("click", () => { if (state.chatUrl) invoke("open_url", { url: state.chatUrl }); });

  // icon rail when the sidebar is collapsed
  const railGo = (fn) => () => {
    const layout = $(".layout");
    if (layout && layout.classList.contains("side-collapsed")) {
      togglePanel("left");
      setTimeout(fn, 340);
    } else {
      fn();
    }
  };
  $("#rail-new").addEventListener("click", railGo(() => { if (!state.busy) send({ cmd: "new_chat" }); }));
  $("#rail-resume").addEventListener("click", railGo(() => { if (!state.busy) send({ cmd: "resume_last" }); }));
  $("#rail-model").addEventListener("click", railGo(() => openPicker()));
  $("#rail-auth").addEventListener("click", railGo(() => openAuthModal(state.provider === "deepseek" ? "deepseek" : "perplexity", true)));
  $("#rail-settings").addEventListener("click", railGo(openSettings));

  // chat search + archived
  const chatSearchInput = $("#chat-search");
  chatSearchInput.addEventListener("input", () => {
    if (!opt("search")) { toast("warn", "Chat search is off — turn it on in Settings."); chatSearchInput.value = ""; return; }
    const q = chatSearchInput.value.trim();
    $("#chat-search-clear").classList.toggle("hidden", !q);
    state.chatQuery = q;
    clearTimeout(state.searchTimer);
    if (!q) { state.searchResults = null; renderChats(); return; }
    state.searchTimer = setTimeout(() => send({ cmd: "search_chats", query: q }), 220);
  });
  chatSearchInput.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); clearChatSearch(); chatSearchInput.blur(); }
  });
  $("#chat-search-clear").addEventListener("click", () => { clearChatSearch(); chatSearchInput.focus(); });
  $("#archived-toggle").addEventListener("click", () => { state.showArchived = !state.showArchived; renderChats(); });

  // chat header actions
  $("#btn-sync-history").addEventListener("click", () => { if (state.busy) { toast("warn", "Busy — stop the current task first."); return; } if (!state.chatId) { toast("warn", "No chat open yet — send a task first."); return; } send({ cmd: "sync_history", chat_id: state.chatId }); });
  $("#btn-export").addEventListener("click", (e) => { if (!state.chatId) { toast("warn", "No chat open yet — send a task first."); return; } send({ cmd: "export_chat", format: e.shiftKey ? "json" : "md", chat_id: state.chatId }); });
  $("#btn-share").addEventListener("click", () => { if (!state.chatId) { toast("warn", "No chat open yet — send a task first."); return; } send({ cmd: "share_chat", chat_id: state.chatId }); });

  // composer + mode
  $$("#mode-seg .seg-btn").forEach((b) => b.addEventListener("click", () => { if (!state.busy) setMode(b.dataset.mode); }));
  const ta = $("#input");
  ta.addEventListener("input", autoGrow);
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runTask(); } });
  $("#btn-run").addEventListener("click", runTask);
  $("#btn-pause").addEventListener("click", () => { if (state.busy) send({ cmd: "pause", paused: !state.paused }); });
  $("#btn-stop").addEventListener("click", () => stopTask());

  // composer drag & drop (internal file tree -> path)
  const comp = $("#composer");
  comp.addEventListener("dragover", (e) => { if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("text/plain")) { e.preventDefault(); comp.classList.add("dragging"); } });
  comp.addEventListener("dragleave", () => comp.classList.remove("dragging"));
  comp.addEventListener("drop", (e) => {
    comp.classList.remove("dragging");
    const txt = e.dataTransfer ? e.dataTransfer.getData("text/plain") : "";
    const files = e.dataTransfer ? Array.from(e.dataTransfer.files || []) : [];
    if (files.length) return; // OS drop handled by Tauri event
    if (!txt) return;
    e.preventDefault();
    insertIntoInput([txt.trim()]);
  });

  // transcript
  const t = $("#transcript");
  t.addEventListener("scroll", updateToBottom);
  t.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-href]");
    if (a) { e.preventDefault(); invoke("open_url", { url: a.dataset.href }); return; }
    const dt = e.target.closest(".diff-toggle");
    if (dt) {
      const diff = dt.closest(".diff");
      if (diff) { const collapsed = diff.classList.toggle("collapsed"); dt.textContent = collapsed ? "Show" : "Hide"; }
      return;
    }
    const dop = e.target.closest(".diff-open");
    if (dop) { openFileInViewer(dop.dataset.path || ""); return; }
    const rt = e.target.closest(".tool-retry");
    if (rt) {
      if (state.busy) { toast("warn", "Busy — stop the current task first."); return; }
      if (!opt("retry_tool")) { toast("warn", "Retry tool calls is off — turn it on in Settings."); return; }
      setStatus(`Retrying ${rt.dataset.retry || "tool"}…`, "working");
      send({ cmd: "retry_tool", name: rt.dataset.retry || "" });
      return;
    }
    const rw = e.target.closest(".rewind-btn");
    if (rw) {
      if (state.busy) { toast("warn", "Busy — stop the current task first."); return; }
      if (!opt("checkpoints")) { toast("warn", "Checkpoints & rewind are off — turn them on in Settings."); return; }
      send({ cmd: "rewind", message_index: Number(rw.dataset.rewind), chat_id: state.chatId });
      return;
    }
    const fco = e.target.closest(".fc-open");
    if (fco && fco.dataset.open) { invoke("open_url", { url: fco.dataset.open }); return; }
    const fcs = e.target.closest(".fc-save");
    if (fcs) {
      if (!opt("send_to_workspace")) { toast("warn", "Save to workspace is off — turn it on in Settings."); return; }
      toast("info", "Saving " + (fcs.dataset.name || "file") + "…");
      send({ cmd: "save_artifact", url: fcs.dataset.url || "", name: fcs.dataset.name || "", asset_id: fcs.dataset.asset || "" });
      return;
    }
  });
  $("#attach-strip").addEventListener("click", (e) => {
    const rm = e.target.closest("button[data-i]");
    if (!rm) return;
    const i = Number(rm.dataset.i);
    if (i >= 0) { state.attachments.splice(i, 1); renderAttachStrip(); }
  });
  $("#btn-bottom").addEventListener("click", () => scrollBottom(true));

  // right panel tabs / tools
  $$("#right-tabs .seg-btn").forEach((b) => b.addEventListener("click", () => setRightTab(b.dataset.tab)));
  $("#btn-reload").addEventListener("click", reloadPreview);
  $("#btn-open-preview").addEventListener("click", () => { if (state.previewPath && state.previewPort) invoke("open_url", { url: `http://127.0.0.1:${state.previewPort}/${state.previewPath.split("/").map(encodeURIComponent).join("/")}` }); });
  $("#btn-files-refresh").addEventListener("click", refreshFiles);

  // collapsible sidebars (left: chats/settings, right: preview/files)
  $("#btn-toggle-left").addEventListener("click", () => togglePanel("left"));
  $("#btn-toggle-right").addEventListener("click", () => togglePanel("right"));
  loadPanelState();

  // splitter resize
  const split = $("#splitter");
  let dragStart = null;
  split.addEventListener("mousedown", (e) => {
    dragStart = { x: e.clientX, w: $("#right-panel").getBoundingClientRect().width };
    split.classList.add("drag");
    document.body.style.cursor = "col-resize";
    e.preventDefault();
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragStart) return;
    const next = applyRightWidth(dragStart.w - (e.clientX - dragStart.x));
    try { localStorage.setItem("geepsick.rightw", String(next)); } catch (_) {}
  });
  window.addEventListener("mouseup", () => {
    if (!dragStart) return;
    dragStart = null;
    split.classList.remove("drag");
    document.body.style.cursor = "";
    if (state.previewPath) reloadPreview();
  });

  // no browser context menu (Back / Refresh / Save as) inside the app; keep it for text fields
  document.addEventListener("contextmenu", (e) => {
    const t = e.target;
    if (t && t.closest && t.closest("input, textarea")) return;
    e.preventDefault();
  });

  // modals escape + panel shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      if (state.paletteOpen) closePalette(); else openPalette();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "b" || e.key === "B")) {
      e.preventDefault();
      togglePanel(e.shiftKey ? "right" : "left");
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "." || e.key === "Period")) {
      e.preventDefault();
      stopTask();
      return;
    }
    if (e.key === "Escape") {
      if (state.authOpen) closeAuthModal();
      else if (!$("#modal").classList.contains("hidden")) answerConfirm(false);
      else if (!$("#settings-modal").classList.contains("hidden")) closeSettings();
      else if (state.renameOpen) closeRename();
      else if (state.paletteOpen) closePalette();
      else if (state.pickerOpen) closePicker();
    }
  });
  $("#modal-allow").addEventListener("click", () => answerConfirm(true));
  $("#modal-deny").addEventListener("click", () => answerConfirm(false));
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") answerConfirm(false); });

  // palette modal
  const palInput = $("#palette-input");
  palInput.addEventListener("input", () => { state.paletteIdx = 0; renderPalette(palInput.value); });
  palInput.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); movePalette(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); movePalette(-1); }
    else if (e.key === "Enter") { e.preventDefault(); runPaletteSel(); }
    else if (e.key === "Escape") { e.stopPropagation(); closePalette(); }
  });
  $("#palette-modal").addEventListener("click", (e) => { if (e.target.id === "palette-modal") closePalette(); });

  // rename modal
  $("#rename-save").addEventListener("click", saveRename);
  $("#rename-cancel").addEventListener("click", closeRename);
  $("#rename-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); saveRename(); }
    else if (e.key === "Escape") { e.stopPropagation(); closeRename(); }
  });
  $("#rename-modal").addEventListener("click", (e) => { if (e.target.id === "rename-modal") closeRename(); });

  // restore splitter width (keeps the chat column at least 400px wide)
  try {
    const wv = parseFloat(localStorage.getItem("geepsick.rightw"));
    if (wv) applyRightWidth(wv);
  } catch (_) {}
  window.addEventListener("resize", () => {
    const cur = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--right-w"));
    if (cur) applyRightWidth(cur);
  });
}
function rightWidthBounds() {
  const layout = $(".layout");
  const rootStyle = getComputedStyle(document.documentElement);
  const collapsed = layout && layout.classList.contains("side-collapsed");
  const sidebar = collapsed
    ? ((layout && layout.classList.contains("rail")) ? 54 : 0)
    : (parseFloat(rootStyle.getPropertyValue("--side-w")) || 276);
  const max = Math.max(300, Math.min(640, window.innerWidth - sidebar - 46 - 420));
  return { min: 300, max };
}
function applyRightWidth(w) {
  const b = rightWidthBounds();
  const next = Math.min(b.max, Math.max(b.min, w));
  document.documentElement.style.setProperty("--right-w", next + "px");
  return next;
}

/* ------------------------------------------------------------------ collapsible panels */
function panelOpen(which) {
  const layout = $(".layout");
  if (!layout) return true;
  return !layout.classList.contains(which === "left" ? "side-collapsed" : "right-collapsed");
}
function syncRail() {
  const layout = $(".layout");
  if (!layout) return;
  const on = layout.classList.contains("side-collapsed") && opt("icon_rail");
  layout.classList.toggle("rail", on);
  const left = $("#btn-toggle-left");
  if (left) left.title = on ? "Expand sidebar  (Ctrl+B)" : "Collapse sidebar  (Ctrl+B)";
}
function updatePanelButtons() {
  const left = $("#btn-toggle-left");
  const right = $("#btn-toggle-right");
  if (left) left.setAttribute("aria-expanded", String(panelOpen("left")));
  if (right) right.setAttribute("aria-expanded", String(panelOpen("right")));
  syncRail();
}
function loadPanelState() {
  const layout = $(".layout");
  if (!layout) return;
  let leftOpen = true;
  let rightOpen = true;
  try {
    leftOpen = localStorage.getItem("geepsick.sidebar") !== "0";
    rightOpen = localStorage.getItem("geepsick.right") !== "0";
  } catch (_) {}
  layout.classList.toggle("side-collapsed", !leftOpen);
  layout.classList.toggle("right-collapsed", !rightOpen);
  updatePanelButtons();
  syncRail();
  if (state.pickerOpen) closePicker();
}
function togglePanel(which) {
  const layout = $(".layout");
  if (!layout) return;
  const key = which === "left" ? "geepsick.sidebar" : "geepsick.right";
  const cls = which === "left" ? "side-collapsed" : "right-collapsed";
  const collapsed = layout.classList.toggle(cls);
  try { localStorage.setItem(key, collapsed ? "0" : "1"); } catch (_) {}
  updatePanelButtons();
  syncRail();
  if (which === "left") {
    if (state.pickerOpen) closePicker();
    // the preview pane width may change when the sidebar opens/closes
    requestAnimationFrame(() => { if (state.previewPath) reloadPreview(); });
  } else if (!collapsed) {
    const cur = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--right-w"));
    if (cur) applyRightWidth(cur);
    requestAnimationFrame(() => { if (state.previewPath) reloadPreview(); else refreshFiles(); });
  }
}

async function bindOsDragDrop() {
  // Tauri v2 OS drag & drop (files from Explorer)
  try {
    const webview = TAURI.webview && TAURI.webview.getCurrentWebview ? TAURI.webview.getCurrentWebview() : null;
    if (!webview || !webview.onDragDropEvent) return;
    await webview.onDragDropEvent((event) => {
      const p = event.payload || {};
      if (p.type === "over" || p.type === "enter") { $("#drop-overlay").classList.remove("hidden"); }
      else if (p.type === "leave") { $("#drop-overlay").classList.add("hidden"); }
      else if (p.type === "drop") {
        $("#drop-overlay").classList.add("hidden");
        const paths = p.paths || [];
        if (paths.length) send({ cmd: "import_paths", paths });
      }
    });
  } catch (e) { console.warn("OS drag-drop unavailable", e); }
}

async function boot() {
  applyOptionsUI();
  bindUI();
  await bindOsDragDrop();
  await listen("backend", (event) => {
    let ev;
    try { ev = JSON.parse(event.payload); } catch (_) { return; }
    try { handleEvent(ev); } catch (err) { console.error("event error", err, ev); }
  });
  await listen("backend_boot_error", (event) => {
    toast("error", "Could not start the Python bridge: " + event.payload, 12000);
    setStatus("Backend failed to start", "error");
  });
  setMode("task");
  updateModelUI();
  send({ cmd: "init" });
}

window.addEventListener("DOMContentLoaded", boot);
