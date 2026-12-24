// DeepSeek PoW helper: runs the site's own JS solver under Node.
// usage: node ds_pow.js <challenge.json>   -> prints {"algorithm","challenge","salt","answer","signature"} or {"error":...}
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const dir = __dirname;
process.on("uncaughtException", (e) => { console.log(JSON.stringify({ error: String(e && e.message || e) })); process.exit(0); });
process.on("unhandledRejection", (e) => { console.log(JSON.stringify({ error: String(e && e.message || e) })); process.exit(0); });
let inbound = null;
const placeholder = () => {};
globalThis.self = globalThis;
globalThis.onmessage = placeholder;
globalThis.location = { href: "https://fe-static.deepseek.com/chat/static/76608.8f2a9fa413.js" };
globalThis.postMessage = (m) => { inbound = m; };
globalThis.importScripts = (...urls) => {
  for (const u of urls) {
    const n = String(u).split("/").pop();
    const f = path.join(dir, "ds_worker_data.js");
    if (n.includes("8138") && fs.existsSync(f)) vm.runInThisContext(fs.readFileSync(f, "utf8"), { filename: n });
  }
};
vm.runInThisContext(fs.readFileSync(path.join(dir, "ds_worker.js"), "utf8"), { filename: "ds_worker.js" });
setTimeout(() => {
  if (globalThis.onmessage === placeholder) { console.log(JSON.stringify({ error: "solver not installed" })); process.exit(0); }
  try {
    const challenge = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
    globalThis.onmessage({ data: { type: "pow-challenge", challenge } });
    console.log(JSON.stringify(inbound || { error: "no reply" }));
  } catch (e) { console.log(JSON.stringify({ error: String(e && e.message || e) })); }
  process.exit(0);
}, 80);
