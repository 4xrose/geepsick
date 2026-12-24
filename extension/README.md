# gagaa session sync — Chrome extension

Pairs with the running **gagaa** desktop app (`gagaa.exe`) and pushes your browser sessions automatically, so you never paste cookies by hand.

## What it does

- Watches the `__Secure-next-auth.session-token` cookie on **perplexity.ai** (single cookie or `.0`/`.1` chunks).
- Reads `localStorage["userToken"]` from any open **chat.deepseek.com** tab.
- Finds gagaa on `127.0.0.1:8791–8799`, pairs once (the token is stored in `chrome.storage.local`), then POSTs fresh sessions to `/sync`.
- gagaa verifies every session **live** before writing `.env`; bad/expired sessions are rejected and reported in the popup.
- Sync triggers: cookie change, tab load on either site, install/startup, and a 1-minute alarm.

## Install (unpacked)

1. Open `chrome://extensions` → enable **Developer mode**.
2. **Load unpacked** → select this `extension` folder.
3. Launch `gagaa.exe` and log in at perplexity.ai / chat.deepseek.com in Chrome.
4. Click the gagaa icon in the toolbar → **Sync now** if you don't want to wait for the auto-sync.

## How pairing works

- Discovery: `GET http://127.0.0.1:<port>/ping` → `{"app":"gagaa"}` across ports 8791–8799.
- Pair: `POST /pair` — the hub only answers requests whose `Origin` is `chrome-extension://…` and returns the per-install token.
- Sync: `POST /sync` with `X-Gagaa-Token` and JSON `{ "perplexity": "...", "deepseek": "...", "trigger": "..." }`.
- Status: `GET /status` with `X-Gagaa-Token` → paired flag + last sync results.

Token lives in `%LOCALAPPDATA%\gagaa\pair.json` (or `$GAGAA_HOME/pair.json`) on the gagaa side and in `chrome.storage.local` on the extension side — nothing is sent anywhere except loopback.

## Popup

- Pairing pill: `paired · :8791` / `not paired` / `gagaa offline`.
- Per-provider status: found / verified (with user email) / rejected.
- **Sync now**, open Perplexity, open DeepSeek, and an auto-sync toggle.

## Files

| file | role |
|---|---|
| `manifest.json` | MV3 manifest, permissions, host permissions |
| `background.js` | discovery, pairing, cookie/token capture, sync triggers, dedupe |
| `popup.html` / `popup.css` / `popup.js` | toolbar UI |
| `icons/` | 16/32/48/128 px icons |

## Permissions explained

| permission | why |
|---|---|
| `cookies` | read the Perplexity session cookie |
| `scripting`, `tabs` | read `localStorage.userToken` from chat.deepseek.com tabs and detect navigation |
| `storage` | keep the pairing token and last sync state |
| `alarms` | 1-minute background sync |
| host permissions | perplexity.ai, chat.deepseek.com, `http://127.0.0.1/*` |
