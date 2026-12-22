# n8n 2.x Workflow Integration (`workflows/n8n/`)

Sanitised n8n workflows coordinating discovery, Gmail job alerts, recruiter reply tracking, and explicit Telegram human approval through the loopback-only Python HTTP API (`127.0.0.1:8787`).

## Security & Architecture Rules
- **No `executeCommand` nodes:** Compatible with `n8n` 2.x default `nodes.nodesExclude` security settings.
- **No auto-submission:** Approving a package via Telegram marks `applications.status = 'approved'` and opens/displays the apply link for your manual submission.
- **Telegram callback authorization:** `04_telegram_human_approval_queue.json` verifies both the sender `chat.id` / `from.id` matches `$env.TELEGRAM_CHAT_ID` and `callback_query.data` matches `^(approve_primary|approve_alternative|reject):pkg_[0-9a-f]+$` before routing into explicit `approve_` or `reject:` branches.
- **Zero committed secrets:** Store Gmail OAuth2, Telegram Bot, and `Local Python API Bearer Auth` (`httpBearerAuth`) credentials inside n8n's credential store; set `LOCAL_API_TOKEN` (>= 16 chars), `TELEGRAM_CHAT_ID`, and `TELEGRAM_BOT_TOKEN` in your local gitignored `.env`.
- **100% local Telegram button polling (no public tunnel):** `04_telegram_human_approval_queue.json` polls `POST /telegram/poll-callbacks` every 15 seconds using outbound `getUpdates` (with automatic `deleteWebhook` recovery if needed) and replies with confirmation or validation-block messages.

## Quick Setup
1. Generate a strong local API token and set in `.env`:
   - `LOCAL_API_HOST=127.0.0.1`
   - `LOCAL_API_PORT=8787`
   - `LOCAL_API_TOKEN=<32+ char random secret>`
   - `TELEGRAM_CHAT_ID=<numeric Telegram user/chat id>`
   - `TELEGRAM_BOT_TOKEN=<Telegram BotFather token for local callback polling>`
2. Configure `n8n` 2.x environment before starting n8n:
   - `n8n` 2.x blocks `$env.*` access inside workflow expressions by default. Set `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` and export `TELEGRAM_CHAT_ID` in n8n's environment (or enter your chat ID directly into the Telegram nodes in the n8n UI), or use `.\scripts\start_local_orchestration.ps1`.
   - Create an n8n **Header/Bearer Auth** credential (`httpBearerAuth`) named `Local Python API Bearer Auth` whose token matches `LOCAL_API_TOKEN`.
   - Bind `Gmail OAuth2 Account` and `Telegram Bot Account` credentials in the n8n UI after importing workflows from `workflows/n8n/`, and toggle Workflow `04` **Active** so 15-second callback polling runs automatically.
   - For `02_gmail_job_alerts_ingestion.json`, ensure your Gmail filter applies the `"Job Alerts"` label (`q: label:"Job Alerts"`).
3. Start the Python localhost bridge (and n8n):
   ```powershell
   .\scripts\start_local_orchestration.ps1
   ```

## Local API Endpoints
- `POST /discovery/run` — Execute enabled ToS-safe ATS/API discovery adapters.
- `POST /matching/run` — Deterministic + optional AI job matching returning enriched `top_matches` (`company_name`, `title`, `primary_url`).
- `POST /packages/prepare` — Bounded auto-package preparation (`max_packages`, `min_score`) skipping already-packaged jobs and compiling local ATS PDFs (`TR-020`, `TR-021`).
- `GET /approval-queue` & `POST /approval-queue/{package_id}/{approve,reject}` — Human-in-the-loop review and gating.
- `POST /packages/{package_id}/send-telegram-pdf` — Locally rehydrate contact header and send the selected tailored PDF via Telegram `sendDocument` (`TR-021`).
- `POST /applications/{application_id}/submit` — Mark an approved application as manually submitted so Workflow `03` tracks recruiter replies (`TR-023`).
- `POST /telegram/poll-callbacks` — Outbound `getUpdates` polling (`next_offset` persisted in `system_events`; optional `include_commands: true` for `/tailor` commands).
- `POST /telegram/tailor` — On-demand public HTTPS URL (SSRF-guarded) or pasted JD scoring and package preparation (`TR-022`).
- `GET /feedback/summary` — Exact descriptive SQL feedback aggregates keeping evidence types strictly separate (`TR-011`).
- `GET /ui` — Local dark-mode review console (`http://127.0.0.1:8787/ui`) with pinned **`View My Primary Resume`**, searchable **Job Recommendations**, side-by-side **Primary vs. Alternative** PDF previews, and 1-click Approve/Reject/Send-to-Telegram controls.
- `GET /recommendations` — Ranked job evaluations joined with matched/missing skills and latest package status.
- `POST /packages/prepare-one` — On-demand package preparation for a single job from the Web UI.
- `GET /resumes/base-pdf` & `GET /packages/{package_id}/pdf/{primary|alternative}` — Bearer-authenticated inline PDF endpoints.
- `POST /telegram/send-base-resume` — Send your base primary resume PDF (`data/*.pdf`) to Telegram on demand (also matched by `/resume` or `/primary` in `POST /telegram/poll-callbacks`).
