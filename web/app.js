/* geepsick chat — small chat-only web client */
(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const LS = {
    get(k, d) { try { const v = localStorage.getItem("geepsick." + k); return v == null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem("geepsick." + k, JSON.stringify(v)); } catch (_) {} },
  };

  const state = {
    provider: LS.get("provider", "perplexity"),
    models: {},          // provider -> [{id,label}]
    model: LS.get("models", {}),
    sid: LS.get("sid", "") || newSid(),
    history: [],         // [{role:'user'|'assistant', text, atts?}]
    busy: false,
    abort: null,
    pending: [],         // attachments waiting to be sent: {localId, name, size, kind, status, serverId, error, previewUrl}
    attSeq: 0,
    viewer: null,        // open file in the built-in viewer
    version: "",         // UI/server fingerprint from /api/version (hot reload pill)
  };
  const MAX_UPLOAD = 20 * 1024 * 1024;
  const DEFAULT_MODEL = { perplexity: "claudefable52", deepseek: "deepseek-chat" };
  const ALLOWED_EXT = ["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "txt", "md", "csv", "json", "py", "js", "ts", "html", "css", "xml", "yaml", "yml", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "log", "toml", "ini", "c", "cpp", "h", "java", "go", "rs", "rb", "php", "sql", "sh", "zip"];

  function newSid() {
    const s = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(36).slice(2)).replace(/-/g, "");
    LS.set("sid", s);
    return s;
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  /* ---------------------------------------------------------- toasts */
  function toast(kind, msg, ms) {
    const el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 260); }, ms || (kind === "error" ? 6000 : 3200));
  }

  /* ---------------------------------------------------------- auth */
  async function tryEnter(code) {
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
    if (r.ok) return true;
    return false;
  }
  async function authed() {
    const r = await fetch("/api/config", { headers: { Accept: "application/json" } });
    return r.ok;
  }
  async function boot() {
    // already have a valid cookie?
    if (await authed()) return enterApp();
    // a ?code= in the URL (share link)
    const u = new URL(location.href);
    const q = u.searchParams.get("code");
    if (q) {
      const ok = await tryEnter(q);
      u.searchParams.delete("code");
      history.replaceState(null, "", u.pathname + (u.search ? u.search : "") + u.hash);
      if (ok) return enterApp();
      $("#gate-err").textContent = "That link's code is wrong or expired.";
    }
    $("#gate-code").focus();
  }
  async function enterApp() {
    $("#gate").classList.add("hidden");
    $("#app").classList.remove("hidden");
    await loadConfig();
    restoreHistory();
    $("#input").focus();
  }

  /* ---------------------------------------------------------- config */
  async function loadConfig() {
    try {
      const r = await fetch("/api/config", { headers: { Accept: "application/json" } });
      if (r.status === 401) return showGate();
      const data = await r.json();
      for (const p of data.providers || []) {
        state.models[p.id] = p.models || [];
        if (p.error) console.warn("models", p.id, p.error);
      }
    } catch (e) {
      toast("error", "Could not reach the server.");
    }
    if (!state.models[state.provider] || !state.models[state.provider].length) state.provider = "perplexity";
    renderProviders();
    renderModels();
    updateOnline();
  }
  function showGate() {
    $("#app").classList.add("hidden");
    $("#gate").classList.remove("hidden");
  }
  function renderProviders() {
    $$("#provider-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.provider === state.provider));
  }
  function currentModel() {
    const list = state.models[state.provider] || [];
    let m = state.model[state.provider];
    if (!list.some((x) => x.id === m)) {
      const pref = DEFAULT_MODEL[state.provider];
      if (pref && list.some((x) => x.id === pref)) m = pref;
      else m = list.length ? list[0].id : "";
    }
    return m;
  }
  function renderModels() {
    const sel = $("#model");
    const list = state.models[state.provider] || [];
    const cur = currentModel();
    sel.innerHTML = "";
    for (const m of list) {
      const o = document.createElement("option");
      o.value = m.id;
      o.textContent = m.label;
      if (m.id === cur) o.selected = true;
      sel.appendChild(o);
    }
    if (cur) state.model[state.provider] = cur;
    updateFoot();
  }
  function updateFoot() {
    const m = currentModel();
    const list = state.models[state.provider] || [];
    const hit = list.find((x) => x.id === m);
    $("#model-foot").textContent = (state.provider === "deepseek" ? "DeepSeek" : "Perplexity") + (hit ? " · " + hit.label : "");
  }
  function updateOnline() {
    const el = $("#online");
    el.className = "online" + (state.busy ? " busy" : "");
  }

  /* ---------------------------------------------------------- markdown */
  function renderInline(escaped) {
    const boldParts = escaped.split("**");
    return boldParts.map((seg, bi) => {
      const isBold = bi % 2 === 1;
      const codeParts = seg.split(/(`[^`\n]+`)/);
      const html = codeParts.map((p, i) => {
        if (i % 2 === 1) return `<code class="inline">${p.slice(1, -1)}</code>`;
        return p.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      }).join("");
      return isBold ? `<strong>${html}</strong>` : html;
    }).join("");
  }
  function renderBlocks(escaped) {
    const lines = escaped.split("\n");
    let html = "";
    let para = [];
    let list = null;
    let quote = [];
    const flushPara = () => { if (para.length) { html += `<p>${para.map(renderInline).join("<br>")}</p>`; para = []; } };
    const flushList = () => { if (list) { html += `</${list}>`; list = null; } };
    const flushQuote = () => { if (quote.length) { html += `<blockquote>${quote.map(renderInline).join("<br>")}</blockquote>`; quote = []; } };
    for (const raw of lines) {
      const line = raw.replace(/\s+$/, "");
      const h = line.match(/^\s{0,3}(#{1,4})\s+(.*)$/);
      const ul = line.match(/^\s{0,3}[-*•]\s+(.*)$/);
      const ol = line.match(/^\s{0,3}\d+[.)]\s+(.*)$/);
      const q = line.match(/^\s{0,3}>\s?(.*)$/);
      const hr = /^\s{0,3}([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line);
      if (h) { flushPara(); flushList(); flushQuote(); const n = h[1].length; html += `<h${n}>${renderInline(h[2])}</h${n}>`; continue; }
      if (hr) { flushPara(); flushList(); flushQuote(); html += "<hr>"; continue; }
      if (q) { flushPara(); flushList(); quote.push(q[1]); continue; }
      if (ul) { flushPara(); flushQuote(); if (list !== "ul") { flushList(); html += "<ul>"; list = "ul"; } html += `<li>${renderInline(ul[1])}</li>`; continue; }
      if (ol) { flushPara(); flushQuote(); if (list !== "ol") { flushList(); html += "<ol>"; list = "ol"; } html += `<li>${renderInline(ol[1])}</li>`; continue; }
      if (!line.trim()) { flushPara(); flushList(); flushQuote(); continue; }
      flushList(); flushQuote();
      para.push(line);
    }
    flushPara(); flushList(); flushQuote();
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
        try { await navigator.clipboard.writeText(text); } catch (_) {}
        const old = btn.textContent; btn.textContent = "Copied ✓";
        setTimeout(() => { btn.textContent = old; }, 1300);
      });
    });
  }

  /* ---------------------------------------------------------- messages */
  const messages = () => $("#messages");
  const scroller = () => $("#scroll");
  function nearBottom() { const s = scroller(); return s.scrollHeight - s.scrollTop - s.clientHeight < 130; }
  function toBottom(force) { const s = scroller(); if (force || nearBottom()) s.scrollTop = s.scrollHeight; updateToBottom(); }
  function updateToBottom() { const s = scroller(); $("#to-bottom").classList.toggle("hidden", s.scrollHeight - s.scrollTop - s.clientHeight < 240); }
  function ensureHeroGone() { const h = $("#hero"); if (h) h.remove(); }

  function fmtSize(n) {
    if (n == null) return "";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB";
    return (n / 1024 / 1024).toFixed(1) + " MB";
  }
  function attsHtml(atts) {
    if (!atts || !atts.length) return "";
    return `<div class="bubble-atts">` + atts.map((a) => {
      const img = a.previewUrl && a.kind === "image";
      return `<span class="batt${img ? " batt-img" : ""}"${img ? ` data-src="${esc(a.previewUrl)}" data-name="${esc(a.name || "image")}" title="Click to view"` : ""}>${img ? `<img src="${esc(a.previewUrl)}" alt="" />` : ""}<span>${esc(a.name || "file")}</span></span>`;
    }).join("") + `</div>`;
  }

  function addUser(text, atts) {
    ensureHeroGone();
    const el = document.createElement("div");
    el.className = "msg user";
    el.innerHTML = `<div class="bubble">${attsHtml(atts)}${esc(text)}</div>`;
    messages().appendChild(el);
    toBottom(true);
  }

  /* ---------------------------------------------------------- attachments (pending) */
  function renderPending() {
    const box = $("#attachments");
    box.innerHTML = "";
    if (!state.pending.length) { box.classList.add("hidden"); return; }
    box.classList.remove("hidden");
    for (const a of state.pending) {
      const el = document.createElement("div");
      el.className = "att " + (a.status === "uploading" ? "uploading" : a.status === "error" ? "error" : "");
      el.title = a.name;
      const ico = a.kind === "image" && a.previewUrl
        ? `<img src="${esc(a.previewUrl)}" alt="" />`
        : `<span class="att-file-ico"><svg viewBox="0 0 16 16"><path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3"/></svg></span>`;
      const sub = a.status === "uploading" ? "uploading" : a.status === "error" ? (a.error || "failed") : fmtSize(a.size);
      el.innerHTML = `${ico}<span class="att-meta"><span class="att-name">${esc(a.name)}</span><span class="att-sub ${a.status === "error" ? "err" : ""}">${esc(sub)}</span></span>` +
        `<button type="button" class="att-x" title="Remove" aria-label="Remove">✕</button>`;
      el.querySelector(".att-x").addEventListener("click", () => {
        state.pending = state.pending.filter((x) => x !== a);
        if (a.previewUrl) { try { URL.revokeObjectURL(a.previewUrl); } catch (_) {} }
        renderPending();
      });
      box.appendChild(el);
    }
  }

  async function uploadOne(file) {
    const name = file.name || "file";
    const ext = (name.includes(".") ? name.split(".").pop() : "").toLowerCase();
    const isImage = /^image\//.test(file.type) || ["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg"].includes(ext);
    const a = {
      localId: "a" + (++state.attSeq), name, size: file.size, kind: isImage ? "image" : "file",
      status: "uploading", serverId: "", error: "",
      previewUrl: isImage ? URL.createObjectURL(file) : "",
    };
    if (file.size > MAX_UPLOAD) { a.status = "error"; a.error = "too large (20 MB max)"; state.pending.push(a); renderPending(); return; }
    if (ext && !ALLOWED_EXT.includes(ext)) { a.status = "error"; a.error = "unsupported file type"; state.pending.push(a); renderPending(); return; }
    state.pending.push(a);
    renderPending();
    const fd = new FormData();
    fd.append("sid", state.sid);
    fd.append("provider", state.provider);
    fd.append("file", file, name);
    try {
      const r = await fetch("/api/upload", { method: "POST", body: fd });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        a.status = "error"; a.error = j.error || ("upload failed (" + r.status + ")");
      } else {
        a.status = "ready"; a.serverId = j.id; a.kind = j.kind || a.kind; a.name = j.name || a.name;
      }
    } catch (e) {
      a.status = "error"; a.error = "network error";
    }
    renderPending();
  }

  function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (files.length > 8) toast("warn", "Up to 8 files per message — using the first 8.");
    for (const f of files.slice(0, 8)) uploadOne(f);
  }

  function clearPending() {
    for (const a of state.pending) { if (a.previewUrl) { try { URL.revokeObjectURL(a.previewUrl); } catch (_) {} } }
    state.pending = [];
    renderPending();
  }
  function addAssistantShell(modelLabel) {
    ensureHeroGone();
    const el = document.createElement("div");
    el.className = "msg assistant streaming";
    el.innerHTML = `<div class="avatar"></div><div class="body"><div class="meta"><b>${esc(modelLabel || "model")}</b></div><div class="content"></div></div>`;
    messages().appendChild(el);
    toBottom(true);
    return el;
  }
  function setStreamingText(el, text) {
    if (!el) return;
    el.querySelector(".content").innerHTML = esc(text) + `<span class="cursor-blink"></span>`;
    toBottom(false);
  }
  function fileIconSvg(kind) {
    const k = String(kind || "").toUpperCase();
    if (k.includes("PDF")) return `<svg viewBox="0 0 20 20"><path d="M5 2.5h6.5L15.5 6v11.5H5z"/><path d="M11.5 2.5V6h4"/><path d="M7 12.2h6M7 14.6h4"/></svg>`;
    if (k.includes("DOC")) return `<svg viewBox="0 0 20 20"><path d="M5 2.5h6.5L15.5 6v11.5H5z"/><path d="M11.5 2.5V6h4"/><path d="M7 9.5h6M7 12h6M7 14.5h4"/></svg>`;
    if (k.includes("XLS") || k.includes("CSV") || k.includes("SHEET")) return `<svg viewBox="0 0 20 20"><path d="M5 2.5h6.5L15.5 6v11.5H5z"/><path d="M11.5 2.5V6h4"/><path d="M7 9.5h6v5H7zM10 9.5v5M7 12h6"/></svg>`;
    if (k.includes("IMAGE") || k.includes("PNG") || k.includes("JPG")) return `<svg viewBox="0 0 20 20"><rect x="3" y="4" width="14" height="12" rx="2"/><circle cx="7.2" cy="8" r="1.2"/><path d="M3.6 14l4-3.6 3 2.6 2-1.8 3.6 3"/></svg>`;
    if (k.includes("AUDIO")) return `<svg viewBox="0 0 20 20"><path d="M8 15V5l7-1.5v9.5"/><circle cx="6" cy="15" r="2"/><circle cx="13" cy="13" r="2"/></svg>`;
    return `<svg viewBox="0 0 20 20"><path d="M5 2.5h6.5L15.5 6v11.5H5z"/><path d="M11.5 2.5V6h4"/></svg>`;
  }
  function fileApiUrl(f, inline) {
    const q = "url=" + encodeURIComponent(f.url || "") + "&name=" + encodeURIComponent(f.name || "file") + "&asset_id=" + encodeURIComponent(f.asset_id || "") + (inline ? "&inline=1" : "");
    return "/api/file?" + q;
  }
  function filesHtml(files) {
    if (!files || !files.length) return "";
    return `<div class="files">` + files.map((f) => {
      const dl = fileApiUrl(f, false);
      const data = esc(JSON.stringify({ name: f.name || "file", url: f.url || "", asset_id: f.asset_id || "", type: f.type || "FILE", size: Number(f.size || 0) }));
      return `<a class="file-card" href="${dl}" data-file="${data}" title="Open ${esc(f.name || "file")}">
        <span class="file-ico">${fileIconSvg(f.type || f.name)}</span>
        <span class="file-meta"><span class="file-name">${esc(f.name || "file")}</span><span class="file-sub">${esc(f.type || "file")}${f.size ? " · " + fmtSize(f.size) : ""}</span></span>
        <span class="file-dl"><svg viewBox="0 0 16 16"><path d="M8 2v8M4.5 6.5L8 10l3.5-3.5M2.5 13.5h11"/></svg></span>
      </a>`;
    }).join("") + `</div>`;
  }

  /* ---------------------------------------------------------- built-in file viewer */
  const VIEW_TEXT_EXT = ["txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml", "yaml", "yml", "log", "ini", "cfg", "conf", "toml",
    "py", "js", "mjs", "ts", "jsx", "tsx", "css", "html", "htm", "c", "cpp", "cc", "h", "hpp", "java", "go", "rs", "rb", "php", "sh",
    "bat", "ps1", "sql", "env", "gitignore", "srt", "vtt", "tex", "r", "lua", "dart", "kt", "swift"];
  const VIEW_IMAGE_EXT = ["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif", "ico"];
  const VIEW_AUDIO_EXT = ["mp3", "wav", "ogg", "m4a", "flac", "aac", "opus"];
  const VIEW_VIDEO_EXT = ["mp4", "webm", "mov", "m4v"];

  function extOf(name) {
    const n = String(name || "").toLowerCase();
    const i = n.lastIndexOf(".");
    return i >= 0 ? n.slice(i + 1) : "";
  }
  function viewKind(file) {
    const ext = extOf(file.name);
    const t = String(file.type || "").toUpperCase();
    if (ext === "pdf" || t.includes("PDF")) return "pdf";
    if (VIEW_IMAGE_EXT.includes(ext) || t.includes("IMAGE") || t.includes("PNG") || t.includes("JPG") || t === "SCREENSHOT") return "image";
    if (VIEW_AUDIO_EXT.includes(ext) || t.includes("AUDIO")) return "audio";
    if (VIEW_VIDEO_EXT.includes(ext) || t.includes("VIDEO")) return "video";
    if (VIEW_TEXT_EXT.includes(ext) || t.includes("TEXT") || t.includes("CSV") || t.includes("JSON")) return "text";
    return "other";
  }
  const viewerEl = () => $("#viewer");
  function closeViewer() {
    const v = state.viewer;
    if (v && v.objUrl) { try { URL.revokeObjectURL(v.objUrl); } catch (_) {} }
    state.viewer = null;
    viewerEl().classList.add("hidden");
    const body = $("#viewer-body");
    body.innerHTML = "";
    body.className = "viewer-body";
  }
  function viewerMsg(html) {
    const body = $("#viewer-body");
    body.innerHTML = `<div class="viewer-msg">${html}</div>`;
  }
  function setViewerZoom(z) {
    const v = state.viewer;
    if (!v || !v.img) return;
    v.zoom = Math.min(4, Math.max(0.5, z));
    const img = v.img;
    if (v.zoom <= 1.01) {
      img.classList.remove("zoomed");
      img.style.width = "";
      img.style.height = "";
    } else {
      img.classList.add("zoomed");
      img.style.width = Math.round((v.baseW || img.naturalWidth) * v.zoom) + "px";
      img.style.height = "auto";
    }
  }
  async function openViewer(file) {
    const v = state.viewer || (state.viewer = {});
    if (v.objUrl) { try { URL.revokeObjectURL(v.objUrl); } catch (_) {} }
    Object.assign(v, { file, zoom: 1, objUrl: "", baseW: 0, img: null, kind: viewKind(file) });
    const kind = v.kind;
    const head = {
      title: $("#viewer-title"), sub: $("#viewer-sub"), ico: $("#viewer-ico"),
      zoomIn: $("#viewer-zoom-in"), zoomOut: $("#viewer-zoom-out"), open: $("#viewer-open"), dl: $("#viewer-dl"),
    };
    head.title.textContent = file.name || "file";
    head.sub.textContent = [kind.toUpperCase(), file.size ? fmtSize(file.size) : "", file.type && file.type !== "FILE" ? file.type : ""].filter(Boolean).join(" · ");
    head.ico.innerHTML = fileIconSvg(file.type || file.name);
    head.open.classList.add("hidden");
    head.zoomIn.classList.toggle("hidden", kind !== "image");
    head.zoomOut.classList.toggle("hidden", kind !== "image");
    const dlUrl = file.local ? (file.previewUrl || "#") : fileApiUrl(file, false);
    head.dl.href = dlUrl;
    head.dl.setAttribute("download", file.name || "file");
    const body = $("#viewer-body");
    body.className = "viewer-body";
    body.innerHTML = `<div class="viewer-msg"><div class="viewer-spinner"></div><span>Opening ${esc(file.name || "file")}…</span></div>`;
    viewerEl().classList.remove("hidden");

    // client-side preview (uploaded images shown from a local object URL)
    if (file.local && file.previewUrl) {
      const img = document.createElement("img");
      img.alt = file.name || "";
      img.src = file.previewUrl;
      body.innerHTML = "";
      body.appendChild(img);
      img.onload = () => {
        if (state.viewer !== v) return;
        v.img = img;
        const cw = Math.max(120, body.clientWidth - 36), ch = Math.max(120, body.clientHeight - 36);
        const fit = Math.min(1, cw / img.naturalWidth, ch / img.naturalHeight);
        v.baseW = Math.max(40, Math.round(img.naturalWidth * fit));
        setViewerZoom(1);
      };
      img.addEventListener("click", () => { if (state.viewer === v) setViewerZoom(v.zoom > 1.01 ? 1 : 1.75); });
      return;
    }

    const inlineUrl = fileApiUrl(file, true);
    try {
      if (kind === "text") {
        const res = await fetch(inlineUrl, { credentials: "same-origin" });
        if (!res.ok) throw new Error(await resErr(res));
        const text = await res.text();
        if (state.viewer !== v || viewerEl().classList.contains("hidden")) return;
        const pre = document.createElement("pre");
        pre.textContent = text.length > 400000 ? text.slice(0, 400000) + "\n… (truncated)" : text;
        body.innerHTML = "";
        body.appendChild(pre);
        return;
      }
      if (kind === "other") {
        viewerMsg(`<b>Preview not available for this file type</b><span>${esc(file.name || "file")} — use Download to open it with the app on your device.</span>`);
        return;
      }
      const res = await fetch(inlineUrl, { credentials: "same-origin" });
      if (!res.ok) throw new Error(await resErr(res));
      const blob = await res.blob();
      if (state.viewer !== v || viewerEl().classList.contains("hidden")) return;
      let mime = blob.type || "";
      if (kind === "pdf") mime = "application/pdf";
      if (kind === "image" && !mime.startsWith("image/")) {
        const e = extOf(file.name);
        mime = "image/" + (e === "jpg" ? "jpeg" : e || "png");
      }
      const typed = new Blob([blob], { type: mime });
      v.objUrl = URL.createObjectURL(typed);
      head.open.href = v.objUrl;
      head.open.classList.remove("hidden");
      body.innerHTML = "";
      if (kind === "pdf") {
        body.classList.add("media");
        const fr = document.createElement("iframe");
        fr.title = file.name || "PDF";
        fr.src = v.objUrl;
        body.appendChild(fr);
      } else if (kind === "image") {
        const img = document.createElement("img");
        img.alt = file.name || "";
        body.appendChild(img);
        v.img = img;
        img.onload = () => {
          if (state.viewer !== v) return;
          const cw = Math.max(120, body.clientWidth - 36), ch = Math.max(120, body.clientHeight - 36);
          const fit = Math.min(1, cw / img.naturalWidth, ch / img.naturalHeight);
          v.baseW = Math.max(40, Math.round(img.naturalWidth * fit));
          setViewerZoom(1);
        };
        img.addEventListener("click", () => { if (state.viewer === v) setViewerZoom(v.zoom > 1.01 ? 1 : 1.75); });
        img.src = v.objUrl;
      } else if (kind === "audio") {
        body.classList.add("media");
        const a = document.createElement("audio");
        a.controls = true; a.src = v.objUrl; body.appendChild(a);
      } else if (kind === "video") {
        body.classList.add("media");
        const vid = document.createElement("video");
        vid.controls = true; vid.src = v.objUrl; body.appendChild(vid);
      }
    } catch (err) {
      if (state.viewer !== v) return;
      viewerMsg(`<b>Could not open the file</b><span>${esc(String(err && err.message ? err.message : err).slice(0, 240))}</span><a class="btn primary small" href="${dlUrl}" download="${esc(file.name || "file")}">Download instead</a>`);
    }
  }
  async function resErr(res) {
    try { const j = await res.json(); if (j && j.error) return j.error; } catch (_) {}
    return "request failed (" + res.status + ")";
  }
  function finishAssistant(el, text, thinking, modelLabel, error, files) {
    if (!el) return;
    el.classList.remove("streaming");
    if (error) el.classList.add("error");
    const body = el.querySelector(".body");
    const meta = body.querySelector(".meta");
    if (modelLabel) meta.innerHTML = `<b>${esc(modelLabel)}</b>`;
    const c = body.querySelector(".content");
    if (thinking) {
      const det = document.createElement("details");
      det.className = "thinking";
      det.innerHTML = `<summary>Thinking</summary>${esc(thinking)}`;
      meta.after(det);
    }
    if (text) {
      c.className = "content md";
      c.innerHTML = renderMarkdown(text);
      bindCopy(c);
    } else {
      c.className = "content";
      c.textContent = error || "(empty reply)";
    }
    if (files && files.length) {
      const old = body.querySelector(".files");
      if (old) old.remove();
      const wrap = document.createElement("div");
      wrap.innerHTML = filesHtml(files);
      c.after(wrap.firstElementChild);
    }
    toBottom(false);
  }
  function addError(text) {
    ensureHeroGone();
    const el = document.createElement("div");
    el.className = "msg assistant error";
    el.innerHTML = `<div class="avatar"></div><div class="body"><div class="content"></div></div>`;
    el.querySelector(".content").textContent = text;
    messages().appendChild(el);
    toBottom(true);
  }

  function restoreHistory() {
    const h = LS.get("history", []);
    if (!Array.isArray(h) || !h.length) return;
    state.history = h.slice(-40).map((m) => {
      const o = { role: m.role === "user" ? "user" : "assistant", text: String(m.text || "") };
      if (Array.isArray(m.atts) && m.atts.length) o.atts = m.atts.slice(0, 8).map((a) => ({ name: String(a.name || "file"), kind: a.kind === "image" ? "image" : "file" }));
      if (Array.isArray(m.files) && m.files.length) o.files = m.files.slice(0, 10).map((f) => ({ name: String(f.name || "file"), url: String(f.url || ""), size: Number(f.size || 0), type: String(f.type || "FILE"), asset_id: String(f.asset_id || "") }));
      return o;
    });
    for (const m of state.history) {
      if (m.role === "user") addUser(m.text, m.atts || []);
      else {
        const el = addAssistantShell("geepsick");
        finishAssistant(el, m.text, "", "geepsick", "", m.files || []);
      }
    }
    toBottom(true);
  }
  function saveHistory() {
    LS.set("history", state.history.slice(-40));
  }
  function newChat() {
    if (state.busy) return;
    clearPending();
    state.history = [];
    saveHistory();
    state.sid = newSid();
    messages().innerHTML = heroHtml();
    toBottom(true);
    fetch("/api/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sid: state.sid }) }).catch(() => {});
    $("#input").focus();
  }
  function heroHtml() {
    return `<section class="hero" id="hero"><div class="hero-mark"><span class="mark big"></span></div><h1>What&rsquo;s on your mind?</h1><p>Plain chat, powered by the selected provider. No tools, no agents. Pick a model above and type below.</p></section>`;
  }

  /* ---------------------------------------------------------- send */
  function setBusy(b) {
    state.busy = b;
    $("#btn-send").classList.toggle("hidden", b);
    $("#btn-stop").classList.toggle("hidden", !b);
    $("#btn-new").disabled = b;
    $$("#provider-seg .seg-btn").forEach((x) => { x.disabled = b; });
    $("#model").disabled = b;
    updateOnline();
  }
  function autoGrow() {
    const ta = $("#input");
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 190) + "px";
  }

  async function sendMessage() {
    if (state.busy) return;
    const ta = $("#input");
    let text = ta.value.trim();
    if (state.pending.some((a) => a.status === "uploading")) { toast("warn", "Still uploading — one moment."); return; }
    const ready = state.pending.filter((a) => a.status === "ready" && a.serverId);
    if (!text && !ready.length) {
      if (state.pending.some((a) => a.status === "error")) toast("error", "Remove the failed attachment or try uploading it again.");
      ta.focus();
      return;
    }
    if (!text) text = ready.length === 1 ? "Look at the attached file and tell me what you see." : "Look at the attached files and tell me what you see.";
    const provider = state.provider;
    const model = currentModel();
    if (!model) { toast("warn", "No model available for this provider."); return; }
    const list = state.models[provider] || [];
    const label = (list.find((m) => m.id === model) || {}).label || model;

    const atts = ready.map((a) => ({ name: a.name, kind: a.kind, previewUrl: a.previewUrl }));
    const attIds = ready.map((a) => a.serverId);

    ta.value = ""; autoGrow();
    addUser(text, atts);
    state.history.push({
      role: "user", text,
      ...(atts.length ? { atts: atts.map((a) => ({ name: a.name, kind: a.kind })) } : {}),
    });
    saveHistory();
    clearPending();

    const shell = addAssistantShell(label);
    setBusy(true);
    let streamText = "";
    let gotDone = false;

    const ctrl = new AbortController();
    state.abort = ctrl;

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({ sid: state.sid, prompt: text, provider, model, history: state.history, attachments: attIds }),
        signal: ctrl.signal,
      });
      if (res.status === 401) { finishAssistant(shell, "", "", "", "Session expired — reload and enter the code again."); return; }
      if (!res.ok) {
        let msg = "Request failed (" + res.status + ")";
        try { const j = await res.json(); if (j && j.error) msg = j.error; } catch (_) {}
        finishAssistant(shell, "", "", label, msg);
        return;
      }
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          for (const line of chunk.split("\n")) {
            if (!line.startsWith("data: ")) continue;
            let ev;
            try { ev = JSON.parse(line.slice(6)); } catch (_) { continue; }
            if (ev.type === "delta") {
              streamText = ev.text || streamText;
              setStreamingText(shell, streamText);
            } else if (ev.type === "done") {
              gotDone = true;
              const final = ev.text || streamText || "";
              const files = Array.isArray(ev.files) ? ev.files.slice(0, 10) : [];
              const histMsg = { role: "assistant", text: final };
              if (files.length) histMsg.files = files.map((f) => ({ name: f.name || "file", url: f.url || "", size: Number(f.size || 0), type: f.type || "FILE", asset_id: f.asset_id || "" }));
              state.history.push(histMsg);
              saveHistory();
              finishAssistant(shell, final, ev.thinking || "", label, "", files);
              if (files.length) toast("ok", `Generated ${files.length === 1 ? files[0].name : files.length + " files"} — download below the answer`);
              toBottom(false);
            } else if (ev.type === "error") {
              gotDone = true;
              if (!streamText) finishAssistant(shell, "", "", label, ev.message || "Error");
              else { finishAssistant(shell, streamText, "", label, ""); addError(ev.message || "Error"); }
            }
          }
        }
      }
      if (!gotDone) {
        if (streamText) { state.history.push({ role: "assistant", text: streamText }); saveHistory(); finishAssistant(shell, streamText, "", label, ""); }
        else finishAssistant(shell, "", "", label, "The connection closed before an answer arrived.");
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        if (streamText) finishAssistant(shell, streamText, "", label, "");
        else finishAssistant(shell, "", "", label, "Stopped.");
      } else {
        finishAssistant(shell, "", "", label, "Network error: " + (err && err.message ? err.message : err));
      }
    } finally {
      state.abort = null;
      setBusy(false);
      $("#input").focus();
    }
  }

  async function stop() {
    if (!state.busy) return;
    try { await fetch("/api/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); } catch (_) {}
    // drop the local stream right away; the server has already killed the upstream request
    try { if (state.abort) state.abort.abort(); } catch (_) {}
  }

  /* ---------------------------------------------------------- wiring */
  function wire() {
    $("#gate-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const code = $("#gate-code").value.trim();
      if (!code) return;
      const btn = e.target.querySelector("button");
      btn.disabled = true; $("#gate-err").textContent = "";
      const ok = await tryEnter(code);
      btn.disabled = false;
      if (ok) enterApp();
      else { $("#gate-err").textContent = "Wrong code. Ask the host for the access code."; $("#gate-code").select(); }
    });

    $$("#provider-seg .seg-btn").forEach((b) => b.addEventListener("click", () => {
      if (state.busy || b.dataset.provider === state.provider) return;
      state.provider = b.dataset.provider;
      LS.set("provider", state.provider);
      if (state.pending.length) { clearPending(); toast("warn", "Attachments were cleared — uploads belong to one provider. Attach again."); }
      renderProviders();
      renderModels();
    }));
    $("#model").addEventListener("change", () => {
      state.model[state.provider] = $("#model").value;
      LS.set("models", state.model);
      updateFoot();
    });
    $("#btn-new").addEventListener("click", newChat);
    $("#to-bottom").addEventListener("click", () => toBottom(true));
    const ta = $("#input");
    ta.addEventListener("input", autoGrow);
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendMessage(); }
    });
    $("#btn-send").addEventListener("click", sendMessage);
    $("#btn-stop").addEventListener("click", stop);
    scroller().addEventListener("scroll", updateToBottom);

    // attachments: button, paste, drag & drop
    const fileInput = $("#file-input");
    $("#btn-attach").addEventListener("click", () => { if (!state.busy) fileInput.click(); });
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files.length) handleFiles(fileInput.files);
      fileInput.value = "";
    });
    ta.addEventListener("paste", (e) => {
      const items = e.clipboardData && e.clipboardData.items ? Array.from(e.clipboardData.items) : [];
      const files = items.filter((it) => it.kind === "file" && it.getAsFile()).map((it) => it.getAsFile());
      if (files.length) {
        e.preventDefault();
        // pasted screenshots often arrive as "image.png"; give them a friendlier name
        const named = files.map((f, i) => {
          if (f.name && f.name !== "image.png") return f;
          const ext = ((f.type || "image/png").split("/")[1] || "png").replace("jpeg", "jpg");
          try { return new File([f], `pasted-${Date.now()}-${i + 1}.${ext}`, { type: f.type || "image/png" }); } catch (_) { return f; }
        });
        handleFiles(named);
      }
    });
    const comp = $("#composer");
    const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
    comp.addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); comp.classList.add("dragging"); } });
    comp.addEventListener("dragleave", () => comp.classList.remove("dragging"));
    comp.addEventListener("drop", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.stopPropagation();
      comp.classList.remove("dragging");
      handleFiles(e.dataTransfer.files);
    });
    // don't let a dropped file navigate the page when dropped outside the composer
    window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
    window.addEventListener("drop", (e) => { if (hasFiles(e)) e.preventDefault(); });

    // file viewer: open from generated-file cards and from uploaded image chips
    document.addEventListener("click", (e) => {
      const card = e.target.closest(".file-card[data-file]");
      if (card) {
        e.preventDefault();
        try { openViewer(JSON.parse(card.dataset.file)); } catch (_) { window.location.href = card.getAttribute("href"); }
        return;
      }
      const batt = e.target.closest(".batt-img[data-src]");
      if (batt) { openViewer({ name: batt.dataset.name || "image", kind: "image", local: true, previewUrl: batt.dataset.src }); }
    });
    $("#viewer-close").addEventListener("click", closeViewer);
    viewerEl().addEventListener("click", (e) => { if (e.target === viewerEl()) closeViewer(); });
    $("#viewer-zoom-in").addEventListener("click", () => { if (state.viewer && state.viewer.img) setViewerZoom(state.viewer.zoom + 0.25); });
    $("#viewer-zoom-out").addEventListener("click", () => { if (state.viewer && state.viewer.img) setViewerZoom(state.viewer.zoom - 0.25); });
    document.addEventListener("keydown", (e) => {
      if (!viewerEl().classList.contains("hidden")) {
        if (e.key === "Escape") { e.preventDefault(); closeViewer(); }
        if (state.viewer && state.viewer.img && (e.key === "+" || e.key === "=")) setViewerZoom(state.viewer.zoom + 0.25);
        if (state.viewer && state.viewer.img && e.key === "-") setViewerZoom(state.viewer.zoom - 0.25);
        if (e.key === "0" && state.viewer && state.viewer.img) setViewerZoom(1);
      }
    });

    // hot reload: show a pill when the UI or server code changed underneath us
    $("#update-pill").addEventListener("click", () => location.reload());
    window.addEventListener("resize", () => { if (state.viewer && state.viewer.img) setViewerZoom(state.viewer.zoom); });
  }

  async function pollVersion() {
    try {
      const r = await fetch("/api/version", { cache: "no-store" });
      if (!r.ok) return;
      const j = await r.json();
      if (!state.version) { state.version = j.v; return; }
      if (j.v !== state.version) $("#update-pill").classList.remove("hidden");
    } catch (_) {}
  }
  function startVersionWatch() {
    pollVersion();
    setInterval(pollVersion, 4000);
  }

  window.addEventListener("DOMContentLoaded", () => { wire(); boot(); startVersionWatch(); });
})();
