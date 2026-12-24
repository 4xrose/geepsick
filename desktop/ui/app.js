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
  ext: { paired: false, port: 0, last_sync: null },
  api: { enabled: false, want: false, port: 8790, key: "", base_url: "", error: "" },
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
  $("#btn-new").disabled = b;
  $("#btn-resume").disabled = b;
  $("#model-btn").disabled = b;
  $("#chk-auto").disabled = b;
  $$("#mode-seg .seg-btn").forEach((x) => { x.disabled = b; });
  if (!b) {
    state.awaitingApproval = false;
    state.approvalBusy = false;
    renderPlanActions();
    const t = $("#status-text").textContent;
    if (t.startsWith("Sending") || t.startsWith("Model") || t.startsWith("Reading") || t.startsWith("Running")) {
      setStatus("Ready", "idle");
    }
  }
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
  state.ext = { paired: !!x.paired, port: Number(x.port || 0), last_sync: x.last_sync || null };
  renderExtRow();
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
function renderChats() {
  const wrap = $("#chat-list");
  wrap.innerHTML = "";
  const chats = state.chats || [];
  if (!chats.length) { wrap.innerHTML = `<div class="chat-empty">No chats yet — your sessions will appear here.</div>`; return; }
  for (const c of chats) {
    const m = modelById(c.model);
    const provKey = c.provider === "deepseek" ? "DEEPSEEK" : (m ? m.provider : "");
    const el = document.createElement("button");
    el.type = "button";
    el.className = "chat-item" + (c.id === state.chatId ? " active" : "");
    el.title = `${c.title}\n${c.url || ""}`;
    el.innerHTML =
      `<span class="ci-title">${esc(c.title || "(untitled)")}</span>` +
      `<span class="ci-meta">${badgeHtml(provKey)}<span>${esc(m ? m.label : (c.model || "?"))}</span><span>·</span><span>${esc(fmtWhen(c.updated))}</span></span>`;
    el.addEventListener("click", () => { if (!state.busy) send({ cmd: "open_chat", id: c.id }); });
    wrap.appendChild(el);
  }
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

function appendUser(text) {
  const w = transcript().querySelector(".welcome");
  if (w) w.remove();
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = `<div><div class="bubble">${esc(text)}</div>${timeLabel()}</div>`;
  transcript().appendChild(el);
  scrollBottom(true);
}
function appendAssistant(text) {
  const pin = nearBottom();
  const el = document.createElement("div");
  el.className = "msg assistant";
  el.innerHTML = `<div class="avatar"></div><div class="content md">${renderMarkdown(text)}</div>`;
  transcript().appendChild(el);
  if (pin) scrollBottom(true); else updateToBottom();
  bindCopy(el);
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
function appendTool(name, preview) {
  const pin = nearBottom();
  const el = document.createElement("div");
  el.className = "tool-call spin";
  el.innerHTML =
    `<div class="tool-line"><span class="t-ico"><svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.6v3h-3"/></svg></span><span class="t-name">${esc(name)}</span><span class="t-args">${esc(preview || "")}</span></div>`;
  transcript().appendChild(el);
  if (pin) scrollBottom(true); else updateToBottom();
  return el;
}
function finishTool(name, result, isError) {
  const calls = transcript().querySelectorAll(".tool-call.spin");
  const call = calls[calls.length - 1];
  if (!call) return;
  const pin = nearBottom();
  call.classList.remove("spin");
  const res = document.createElement("div");
  res.className = "tool-res " + (isError ? "error" : "done");
  res.textContent = isError ? String(result || "ERROR").replace(/^ERROR:\s*/, "") : short(String(result || "ok"), 240);
  call.appendChild(res);
  if (pin) scrollBottom(true); else updateToBottom();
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
}

/* Re-render a saved chat's history (user / tool / assistant / note entries) from the bridge. */
function renderTranscript(msgs) {
  const t = transcript();
  t.innerHTML = "";
  state.planEl = null;
  state.streamEl = null;
  let shown = 0;
  for (const m of msgs) {
    if (!m || typeof m !== "object") continue;
    const role = String(m.role || "");
    if (role === "user") {
      const el = document.createElement("div");
      el.className = "msg user";
      el.innerHTML = `<div><div class="bubble">${esc(String(m.text || ""))}</div></div>`;
      t.appendChild(el);
      shown++;
    } else if (role === "tool") {
      const el = document.createElement("div");
      el.className = "tool-call";
      el.innerHTML =
        `<div class="tool-line"><span class="t-ico"><svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.6v3h-3"/></svg></span><span class="t-name">${esc(String(m.name || ""))}</span><span class="t-args">${esc(String(m.preview || ""))}</span></div>`;
      const res = document.createElement("div");
      const raw = String(m.result || "");
      res.className = "tool-res " + (m.error ? "error" : "done");
      res.textContent = m.error ? raw.replace(/^ERROR:\s*/, "") : short(raw || "ok", 240);
      el.appendChild(res);
      t.appendChild(el);
      shown++;
    } else if (role === "assistant") {
      const el = document.createElement("div");
      el.className = "msg assistant";
      el.innerHTML = `<div class="avatar"></div><div class="content md">${renderMarkdown(String(m.text || ""))}</div>`;
      t.appendChild(el);
      bindCopy(el);
      shown++;
    } else if (role === "note") {
      const text = String(m.text || "");
      if (!text) continue;
      t.appendChild(buildNote(text, m.kind || (text.startsWith("error:") ? "error" : "")));
      shown++;
    }
  }
  if (!shown) { welcome(true); return; }
  t.scrollTop = t.scrollHeight;
  updateToBottom();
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
  setBusy(true);
  setStatus(mode === "task" ? "Sending to perplexity.ai…" : (mode === "build" ? "Planning the build…" : "Continuing the build…"), "working");
  send({ cmd: "run", task: text, dir: state.dir, model: state.model, auto_yes: state.autoYes, mode });
}
function runTask() {
  if (state.busy) return;
  const ta = $("#input");
  let text = ta.value.trim();
  if (!text) { toast("warn", "Type a task first."); ta.focus(); return; }
  let mode = state.mode;
  if (/^\/build\s+/i.test(text)) { mode = "build"; text = text.replace(/^\/build\s+/i, ""); }
  else if (/^\/task\s+/i.test(text)) { mode = "task"; text = text.replace(/^\/task\s+/i, ""); }
  else if (/^\/continue\s*$/i.test(text)) { ta.value = ""; autoGrow(); startRun("continue_build", ""); return; }
  if (!state.models.length && !state.initDone) { toast("warn", "Still loading — one moment."); return; }
  if (mode === "build") state.build = null;
  appendUser(text);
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
      if (p.ok) {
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
      if (ev.paths && ev.paths.length) { insertIntoInput(ev.paths); toast("ok", `Attached ${ev.paths.length} file(s)`); scheduleRefresh(); }
      break;
    case "chats":
      state.chats = ev.chats || []; renderChats(); break;
    case "new_chat":
      state.chatUrl = ""; state.chatId = "";
      state.build = null;
      state.awaitingApproval = false;
      applyInfo(ev.info || { usage: { model_calls: 0, tool_calls: 0 }, url: "" });
      welcome(false);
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
      state.build = ev.build ? { ...ev.build, current: -1 } : null;
      state.chatId = (ev.info && ev.info.chat_id) || "";
      state.chatUrl = (ev.info && ev.info.url) || "";
      $("#dir-path").textContent = state.dir; $("#dir-path").title = state.dir;
      updateProviderUI();
      updateModelUI();
      if (Array.isArray(ev.messages) && ev.messages.length) renderTranscript(ev.messages);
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
      break;
    }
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
      finishTool(p.name, p.result, !!p.error);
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
    case "final":
      removeStream();
      appendAssistant(p.text || "");
      break;
    case "chat":
      applyInfo(p);
      refreshChatsSoon();
      break;
    case "confirm":
      showConfirm(p);
      break;
    case "done": {
      removeStream();
      if (state.build && state.busy) break; // build runs emit their own build_done
      setBusy(false);
      if (p.info) applyInfo(p.info);
      if (p.error) {
        appendNote(p.error, "error");
        setStatus("Error: " + short(p.error, 60), "error");
      } else if (p.answer != null) {
        setStatus("Done — type a follow-up, or press New chat for a fresh thread.", "idle");
        notifyDone(true);
      } else {
        setStatus("Stopped.", "idle");
      }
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

  // workspace / actions
  $("#dir-btn").addEventListener("click", () => { if (!state.busy) send({ cmd: "pick_folder" }); });
  $("#btn-new").addEventListener("click", () => { if (!state.busy) send({ cmd: "new_chat" }); });
  $("#btn-resume").addEventListener("click", () => { if (!state.busy) send({ cmd: "resume_last" }); });
  $("#chk-auto").addEventListener("change", (e) => { state.autoYes = e.target.checked; send({ cmd: "set_auto", auto_yes: state.autoYes }); if (state.awaitingApproval && state.autoYes) { state.awaitingApproval = false; renderPlanActions(); } });
  $("#chats-refresh").addEventListener("click", () => send({ cmd: "list_chats" }));
  $("#btn-open-chat").addEventListener("click", () => { if (state.chatUrl) invoke("open_url", { url: state.chatUrl }); });

  // composer + mode
  $$("#mode-seg .seg-btn").forEach((b) => b.addEventListener("click", () => { if (!state.busy) setMode(b.dataset.mode); }));
  const ta = $("#input");
  ta.addEventListener("input", autoGrow);
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runTask(); } });
  $("#btn-run").addEventListener("click", runTask);
  $("#btn-stop").addEventListener("click", () => { if (state.busy) { setStatus("Stopping…", "working"); send({ cmd: "cancel" }); } });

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
    if (a) { e.preventDefault(); invoke("open_url", { url: a.dataset.href }); }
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
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "b" || e.key === "B")) {
      e.preventDefault();
      togglePanel(e.shiftKey ? "right" : "left");
      return;
    }
    if (e.key === "Escape") {
      if (state.authOpen) closeAuthModal();
      else if (!$("#modal").classList.contains("hidden")) answerConfirm(false);
      else if (!$("#settings-modal").classList.contains("hidden")) closeSettings();
      else if (state.pickerOpen) closePicker();
    }
  });
  $("#modal-allow").addEventListener("click", () => answerConfirm(true));
  $("#modal-deny").addEventListener("click", () => answerConfirm(false));
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") answerConfirm(false); });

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
  const sidebar = layout && layout.classList.contains("side-collapsed")
    ? 0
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
function updatePanelButtons() {
  const left = $("#btn-toggle-left");
  const right = $("#btn-toggle-right");
  if (left) left.setAttribute("aria-expanded", String(panelOpen("left")));
  if (right) right.setAttribute("aria-expanded", String(panelOpen("right")));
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
