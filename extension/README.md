# geepsick session sync — Chrome extension

Pairs with the running **geepsick** desktop app (`geepsick.exe`) and pushes your browser sessions automatically, so you never paste cookies by hand.

## What it does

- Watches the `__Secure-next-auth.session-token` cookie on **perplexity.ai** (single cookie or `.0`/`.1` chunks).
- Reads `localStorage["userToken"]` from any open **chat.deepseek.com** tab.
- Finds geepsick on `127.0.0.1:8791–8799`, pairs once (the token is stored in `chrome.storage.local`), then POSTs fresh sessions to `/sync`.
- geepsick verifies every session **live** before writing `.env`; bad/expired sessions are rejected and reported in the popup.
- Sync triggers: cookie change, tab load on either site, install/startup, and a 1-minute alarm.

## Install (unpacked)

1. Open `chrome://extensions` → enable **Developer mode**.
2. **Load unpacked** → select this `extension` folder.
3. Launch `geepsick.exe` and log in at perplexity.ai / chat.deepseek.com in Chrome.
4. Click the geepsick icon in the toolbar → **Sync now** if you don't want to wait for the auto-sync.

## How pairing works

- Discovery: `GET http://127.0.0.1:<port>/ping` → `{"app":"geepsick"}` across ports 8791–8799.
- Pair: `POST /pair` — the hub only answers requests whose `Origin` is `chrome-extension://…` and returns the per-install token.
- Sync: `POST /sync` with `X-Geepsick-Token` and JSON `{ "perplexity": "...", "deepseek": "...", "trigger": "..." }`.
- Status: `GET /status` with `X-Geepsick-Token` → paired flag + last sync results.

Token lives in `%LOCALAPPDATA%\geepsick\pair.json` (or `$GEEPSICK_HOME/pair.json`) on the geepsick side and in `chrome.storage.local` on the extension side — nothing is sent anywhere except loopback.

## Popup

- Pairing pill: `paired · :8791` / `not paired` / `geepsick offline`.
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
