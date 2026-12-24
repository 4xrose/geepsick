// geepsick session sync — background service worker (MV3).
//
// Finds the running geepsick desktop app on 127.0.0.1:8791-8799, pairs once
// (POST /pair with the chrome-extension:// origin), then pushes fresh
// Perplexity + DeepSeek sessions whenever you log in:
//   - Perplexity: __Secure-next-auth.session-token cookie (single or .0/.1 chunks)
//   - DeepSeek:  localStorage["userToken"].value on chat.deepseek.com
// The bridge live-verifies every token before writing .env.

const PORT_FIRST = 8791;
const PORT_LAST = 8799;
const ALARM = "geepsick-sync";

const STORE_DEFAULTS = {
  token: "",
  port: 0,
  autoSync: true,
  lastSync: null,     // { at, trigger, results, error }
  lastHash: "",
  lastRequestSeen: 0, // app-requested sync timestamp already handled (from /status sync_requested)
  sessionState: null, // { perplexity: { found, expiresAt }, deepseek: { found } }
};

let syncing = false;
const debounceTimers = {};

function debounce(name, fn, ms) {
  clearTimeout(debounceTimers[name]);
  debounceTimers[name] = setTimeout(() => { delete debounceTimers[name]; fn(); }, ms);
}

function fnv1a(str) {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(16);
}

async function loadState() {
  return chrome.storage.local.get(STORE_DEFAULTS);
}

async function patchState(patch) {
  return chrome.storage.local.set(patch);
}

// ------------------------------------------------------------------ discovery / pairing
async function discoverPort() {
  for (let port = PORT_FIRST; port <= PORT_LAST; port++) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 350);
    try {
      const res = await fetch(`http://127.0.0.1:${port}/ping`, { cache: "no-store", signal: ctrl.signal });
      clearTimeout(timer);
      if (res.ok) {
        const j = await res.json();
        if (j && j.app === "geepsick") return port;
      }
    } catch {
      clearTimeout(timer);
    }
  }
  return 0;
}

function authFetch(port, path, token, init) {
  const opts = Object.assign({ cache: "no-store" }, init || {});
  opts.headers = Object.assign({}, opts.headers || {}, { "X-Geepsick-Token": token || "" });
  return fetch(`http://127.0.0.1:${port}${path}`, opts).catch(() => null);
}

async function ensurePair(port, token) {
  if (token) {
    const status = await authFetch(port, "/status", token);
    if (status && status.ok) return { port, token };
  }
  try {
    const res = await fetch(`http://127.0.0.1:${port}/pair`, { method: "POST", cache: "no-store" });
    if (!res.ok) return null;
    const j = await res.json();
    if (j && j.token) return { port, token: j.token };
  } catch {
    /* fall through */
  }
  return null;
}

// ------------------------------------------------------------------ session capture
async function readPerplexity() {
  let all = [];
  try {
    all = await chrome.cookies.getAll({ domain: "perplexity.ai" });
  } catch {
    return null;
  }
  const exact = all.find((c) => c.name === "__Secure-next-auth.session-token" && c.value);
  if (exact) return { value: exact.value, expiresAt: exact.expirationDate || 0 };
  const chunks = all
    .filter((c) => /^__Secure-next-auth\.session-token\.\d+$/.test(c.name) && c.value)
    .sort((a, b) => Number(a.name.split(".").pop()) - Number(b.name.split(".").pop()));
  if (chunks.length) {
    return {
      value: chunks.map((c) => c.value).join(""),
      expiresAt: Math.max.apply(null, chunks.map((c) => c.expirationDate || 0)),
    };
  }
  return null;
}

// Runs in the chat.deepseek.com tab's isolated world — localStorage is origin-scoped,
// so the content world sees the page's own userToken.
function readUserTokenInPage() {
  try {
    const raw = localStorage.getItem("userToken");
    if (!raw) return "";
    try {
      const j = JSON.parse(raw);
      if (j && typeof j === "object") return String(j.value || "");
    } catch {
      /* raw token string */
    }
    return String(raw);
  } catch {
    return "";
  }
}

async function readDeepSeek() {
  let tabs = [];
  try {
    tabs = await chrome.tabs.query({ url: "https://chat.deepseek.com/*" });
  } catch {
    return null;
  }
  if (!tabs.length) return null;
  tabs.sort((a, b) => Number(b.active) - Number(a.active));
  for (const tab of tabs) {
    if (!tab.id) continue;
    try {
      const out = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: readUserTokenInPage });
      const val = out && out[0] && out[0].result;
      if (val) return { value: String(val) };
    } catch {
      /* discarded/closed tab — try the next one */
    }
  }
  return null;
}

// ------------------------------------------------------------------ sync
async function recordFailure(trigger, message, extra) {
  const note = Object.assign({ at: Date.now(), trigger, results: {}, error: message }, extra || {});
  await patchState({ lastSync: note });
  return note;
}

async function syncNow(trigger, force) {
  if (syncing) return null;
  syncing = true;
  try {
    const st = await loadState();
    if (!force && st.autoSync === false) return null;
    const payload = {};
    const session = { perplexity: { found: false }, deepseek: { found: false } };

    const p = await readPerplexity();
    if (p && p.value) {
      payload.perplexity = p.value;
      session.perplexity = { found: true, expiresAt: p.expiresAt || 0 };
    }
    const d = await readDeepSeek();
    if (d && d.value) {
      payload.deepseek = d.value;
      session.deepseek = { found: true };
    }
    await patchState({ sessionState: session });

    const keys = Object.keys(payload).sort();
    if (!keys.length) {
      return recordFailure(trigger, "No Perplexity cookie or DeepSeek session found — log in on one of the sites first.");
    }

    const hash = fnv1a(keys.map((k) => k + "=" + payload[k]).join("|"));
    const prev = st.lastSync;
    const prevOk = prev && prev.results && Object.values(prev.results).some((r) => r && r.ok);
    if (!force && hash === st.lastHash && prevOk) {
      return prev; // unchanged since the last successful push
    }

    const port = await discoverPort();
    if (!port) {
      return recordFailure(trigger, "geepsick desktop app is not running — open geepsick.exe, then sync again.");
    }

    let paired = await ensurePair(port, st.token || "");
    if (!paired) return recordFailure(trigger, "geepsick is running but pairing was refused.");
    if (paired.token !== st.token) await patchState({ token: paired.token });

    let res = await authFetch(port, "/sync", paired.token, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ trigger }, payload)),
    });
    if (res && res.status === 401) {
      // token rotated (new geepsick home) — pair once more and retry
      paired = await ensurePair(port, "");
      if (!paired) return recordFailure(trigger, "geepsick rejected the pairing token.");
      await patchState({ token: paired.token });
      res = await authFetch(port, "/sync", paired.token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ trigger }, payload)),
      });
    }
    if (!res) return recordFailure(trigger, "connection to geepsick dropped during sync.");
    const body = await res.json().catch(() => null);
    if (!res.ok || !body || !body.results) {
      return recordFailure(trigger, "geepsick rejected the sync: " + ((body && body.error) || "HTTP " + res.status));
    }

    const anyOk = Object.values(body.results).some((r) => r && r.ok);
    const note = { at: Date.now(), trigger, results: body.results, error: anyOk ? "" : "The stored session was rejected by the site — log in again." };
    await patchState({ lastSync: note, lastHash: anyOk ? hash : st.lastHash, port });
    return note;
  } catch (err) {
    return recordFailure(trigger, "sync error: " + String((err && err.message) || err));
  } finally {
    syncing = false;
  }
}

// ------------------------------------------------------------------ triggers
async function updateBadge(note) {
  try {
    let text = "";
    let color = "#3ecf8e";
    if (note && note.error) {
      text = "!";
      color = "#f26b7d";
    } else if (note && note.at && Date.now() - note.at < 5 * 60 * 1000) {
      text = "\u2713";
      color = "#3ecf8e";
    }
    await chrome.action.setBadgeText({ text });
    if (text) await chrome.action.setBadgeBackgroundColor({ color });
  } catch {
    /* badge is best-effort */
  }
}

// The in-app "Request sync now" button flips sync_requested on /status; force a push when we see it.
async function checkSyncRequest() {
  const st = await loadState();
  if (!st.token) return;
  const port = st.port || (await discoverPort());
  if (!port) return;
  const res = await authFetch(port, "/status", st.token);
  if (!res || !res.ok) return;
  const j = await res.json().catch(() => null);
  const reqAt = Number((j && j.sync_requested) || 0);
  if (reqAt && reqAt > Number(st.lastRequestSeen || 0)) {
    await patchState({ lastRequestSeen: reqAt });
    const note = await syncNow("app-request", true);
    await updateBadge(note);
  }
}

function setupAlarm() {
  chrome.alarms.create(ALARM, { periodInMinutes: 1, delayInMinutes: 0.5 });
}

chrome.runtime.onInstalled.addListener(() => {
  setupAlarm();
  syncNow("install", false).then(updateBadge);
});

chrome.runtime.onStartup.addListener(() => {
  setupAlarm();
  syncNow("startup", false).then(updateBadge);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) {
    checkSyncRequest()
      .then(() => syncNow("alarm", false))
      .then(updateBadge);
  }
});

chrome.cookies.onChanged.addListener((info) => {
  const c = info && info.cookie;
  if (!c || !/perplexity\.ai$/i.test(String(c.domain || "").replace(/^\./, ""))) return;
  if (!String(c.name || "").includes("session-token")) return;
  debounce("pplx-cookie", () => syncNow("perplexity-cookie", false), 1500);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (!changeInfo || changeInfo.status !== "complete") return;
  const url = String((tab && tab.url) || "");
  if (url.startsWith("https://chat.deepseek.com/")) {
    debounce("ds-tab", () => syncNow("deepseek-tab", false), 1500);
  } else if (/^https:\/\/(www\.)?perplexity\.ai\//.test(url)) {
    debounce("pplx-tab", () => syncNow("perplexity-tab", false), 1500);
  }
});

// ------------------------------------------------------------------ popup messages
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (msg.type === "sync-now") {
    syncNow("manual", true).then((note) => {
      updateBadge(note);
      sendResponse({ ok: true, lastSync: note });
    });
    return true;
  }
  if (msg.type === "set-auto") {
    patchState({ autoSync: !!msg.value }).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "refresh-state") {
    (async () => {
      const st = await loadState();
      const port = st.port || (await discoverPort());
      const paired = !!(port && st.token && (await ensurePair(port, st.token)));
      sendResponse({ ok: true, state: st, port, paired });
    })();
    return true;
  }
  return false;
});

setupAlarm();
loadState().then((st) => updateBadge(st.lastSync));
