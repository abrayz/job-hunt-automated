# n8n 2.x Workflow Integration (`workflows/n8n/`)

Sanitised n8n workflows coordinating discovery, Gmail job alerts, recruiter reply tracking, and explicit Telegram human approval through the loopback-only Python HTTP API (`127.0.0.1:8787`).

## Security & Architecture Rules
- **No `executeCommand` nodes:** Compatible with `n8n` 2.x default `nodes.nodesExclude` security settings.
- **No auto-submission:** Approving a package via Telegram marks `applications.status = 'approved'` and opens/displays the apply link for your manual submission.
- **Telegram callback authorization:** `04_telegram_human_approval_queue.json` verifies both the sender `chat.id` / `from.id` matches `$env.TELEGRAM_CHAT_ID` and `callback_query.data` matches `^(approve_primary|approve_alternative|reject):pkg_[0-9a-f]+$` before routing into explicit `approve_` or `reject:` branches.
- **Zero committed secrets:** Store Gmail OAuth2, Telegram Bot, and `Local Python API Bearer Auth` (`httpBearerAuth`) credentials inside n8n's credential store; set `LOCAL_API_TOKEN` (>= 16 chars) and `TELEGRAM_CHAT_ID` in your local gitignored `.env`.

## Quick Setup
1. Generate a strong local API token and set in `.env`:
   - `LOCAL_API_HOST=127.0.0.1`
   - `LOCAL_API_PORT=8787`
   - `LOCAL_API_TOKEN=<32+ char random secret>`
   - `TELEGRAM_CHAT_ID=<numeric Telegram user/chat id>`
2. Configure `n8n` 2.x environment before starting n8n:
   - `n8n` 2.x blocks `$env.*` access inside workflow expressions by default. Set `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` and export `TELEGRAM_CHAT_ID` in n8n's environment (or enter your chat ID directly into the Telegram nodes in the n8n UI).
   - Create an n8n **Header/Bearer Auth** credential (`httpBearerAuth`) named `Local Python API Bearer Auth` whose token matches `LOCAL_API_TOKEN`.
   - Bind `Gmail OAuth2 Account` and `Telegram Bot Account` credentials in the n8n UI after importing workflows from `workflows/n8n/`.
   - For `02_gmail_job_alerts_ingestion.json`, ensure your Gmail filter applies the `"Job Alerts"` label (`q: label:"Job Alerts"`).
3. Start the Python localhost bridge:
   ```powershell
   .\.venv\Scripts\python.exe scripts\run_api_server.py --db data\job_hunt.db
   ```
