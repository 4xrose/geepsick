// geepsick session sync — popup controller.
const $ = (id) => document.getElementById(id);

function send(msg) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(msg, (res) => resolve(res || null));
  });
}

function fmtWhen(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const now = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  if (d.toDateString() === now.toDateString()) return time;
  return d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + time;
}

function fmtExpiry(epochSec) {
  if (!epochSec) return "";
  const d = new Date(epochSec * 1000);
  return "exp " + d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " +
    d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function renderProvider(prefix, prov, session, results) {
  const dot = $("dot-" + prefix);
  const meta = $("meta-" + prefix);
  const res = results ? results[prov] : null;
  const s = session ? session[prov] : null;
  dot.className = "dot";
  meta.className = "meta";
  if (res && res.ok) {
    dot.classList.add("ok");
    meta.classList.add("ok");
    meta.textContent = res.user || "verified";
    meta.title = res.user || "verified";
    return;
  }
  if (res && !res.ok) {
    dot.classList.add("err");
    meta.classList.add("err");
    meta.textContent = "rejected — log in again";
    meta.title = res.error || "";
    return;
  }
  if (s && s.found) {
    dot.classList.add("ok");
    meta.textContent = prov === "perplexity" && s.expiresAt ? "cookie found · " + fmtExpiry(s.expiresAt) : "session found";
    meta.title = "";
    return;
  }
  dot.classList.add("err");
  meta.classList.add("err");
  meta.textContent = prov === "perplexity" ? "not logged in" : "no open chat.deepseek.com tab";
  meta.title = "";
}

function render(view) {
  const state = (view && view.state) || {};
  const port = (view && view.port) || 0;
  const paired = !!(view && view.paired);
  const last = state.lastSync || null;
  const results = last && last.results ? last.results : null;

  const pill = $("pair-pill");
  if (paired && port) {
    pill.className = "pill ok";
    pill.textContent = "paired · :" + port;
    pill.title = "Connected to geepsick.exe on 127.0.0.1:" + port;
  } else if (port) {
    pill.className = "pill warn";
    pill.textContent = "not paired";
    pill.title = "geepsick is running on port " + port + " — press Sync now to pair";
  } else {
    pill.className = "pill err";
    pill.textContent = "geepsick offline";
    pill.title = "Open geepsick.exe so the extension can reach it";
  }

  renderProvider("pplx", "perplexity", state.sessionState, results);
  renderProvider("ds", "deepseek", state.sessionState, results);

  const line = $("last-line");
  const sub = $("last-sub");
  if (!last) {
    line.textContent = "No sync yet — log in on perplexity.ai or chat.deepseek.com.";
    line.style.color = "";
    sub.innerHTML = "&nbsp;";
  } else if (last.error) {
    line.textContent = last.error;
    line.style.color = "var(--red)";
    sub.textContent = (last.trigger ? "trigger: " + last.trigger + " · " : "") + (last.at ? fmtWhen(last.at) : "");
  } else {
    line.textContent = "Synced " + fmtWhen(last.at) + (last.trigger ? " · " + last.trigger : "");
    line.style.color = "";
    const bits = [];
    if (results) {
      for (const prov of ["perplexity", "deepseek"]) {
        const r = results[prov];
        if (!r) continue;
        bits.push(prov + ": " + (r.ok ? "ok" + (r.user ? " (" + r.user + ")" : "") : "rejected"));
      }
    }
    sub.textContent = bits.join(" · ");
  }

  $("chk-auto").checked = state.autoSync !== false;
}

async function refresh() {
  const view = await send({ type: "refresh-state" });
  render(view);
}

async function main() {
  await refresh();

  $("btn-sync").addEventListener("click", async () => {
    const btn = $("btn-sync");
    btn.disabled = true;
    btn.textContent = "Syncing…";
    await send({ type: "sync-now" });
    btn.disabled = false;
    btn.textContent = "Sync now";
    await refresh();
  });

  $("btn-pplx").addEventListener("click", () => chrome.tabs.create({ url: "https://www.perplexity.ai/" }));
  $("btn-ds").addEventListener("click", () => chrome.tabs.create({ url: "https://chat.deepseek.com/" }));

  $("chk-auto").addEventListener("change", async (e) => {
    await send({ type: "set-auto", value: !!e.target.checked });
  });
}

main();
