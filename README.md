# Synth Agent Quotas

Local FastAPI dashboard that shows current rate limits and usage pools across AI providers.

Docs:

- [Four providers only (default scope)](docs/ai-quotas-four-providers.md)
- [Full fetching design (surfaces + API)](docs/ai-quotas-fetching-design.md)

## Scope (`QUOTA_SCOPE` in `.env`)

| Value | Providers polled |
|-------|------------------|
| **`cli`** (default) | **Claude**, **Codex**, **Cursor**, **Antigravity**, plus a Claude API credit check |
| `api` | OpenAI, Anthropic, Gemini API (inference probes + headers), plus the credit check |
| `all` | Every adapter |

## CLI collectors (default scope)

| Card | Method |
|------|--------|
| **Codex** (ChatGPT subscription) | `codex app-server` → `account/rateLimits/read` |
| **Cursor** | Local auth → `GET cursor.com/api/usage-summary` |
| **Claude** (subscription) | `claude -p /usage` or `~/.claude/.cc-statusbar-quota.json` |
| **Antigravity** | `agy -p /usage --output-format json` |
| **Claude API credits** | signed-in `ant` — one-token probe (`ANTHROPIC_API_KEY` is unset for that child) |

**Google consumer quota:** use **Antigravity** (`agy`), not Gemini CLI. Google has ended Code Assist sign-in for individuals on `gemini auth login` — migrate per [antigravity.google](https://antigravity.google). The optional `ENABLE_GEMINI_CLI=true` legacy card is only for old OAuth sessions and is not recommended.

API scope (`api` / `all`) adds OpenAI, Anthropic, and Gemini API probe adapters. The Claude API credit card is present in every scope. It reports whether the signed-in `ant` profile can spend credits. The console dollar balance is not available without an org-admin login.

## Setup

Python 3.11 or newer, plus the signed-in CLIs on this PC. Start the dashboard from the **AI Quotas** desktop shortcut, or:

```powershell
cd <projects-root>\ai-quotas
copy .env.example .env
.\run.cmd
```

`run.cmd` installs what is missing, restarts the app, and leaves it running in the system tray with no window. The dashboard is served at http://127.0.0.1:8790.

Click the tray icon to open the dashboard. Right-click it and choose **Quit** to stop. Starting the shortcut while the app is running opens the dashboard. Logs are in `%LOCALAPPDATA%\AI Quotas\ai-quotas.log`.

To make the desktop shortcut start without a console, run `scripts\install-shortcut.ps1` once.

Claude, Codex, and Antigravity are those installed CLIs. Cursor is read from the signed-in IDE session. API keys in `.env` are used only when `QUOTA_SCOPE` is `api` or `all`.

## Configuration

Settings are read from `.env` (git-ignored). [`config.example.env`](config.example.env) lists every setting with its default.

- **Cards:** `QUOTA_SCOPE` picks the set; each card also has its own switch — `ENABLE_CLAUDE_SUBSCRIPTION`, `ENABLE_ANTHROPIC_API_CREDITS`, `ENABLE_CHATGPT_CODEX`, `ENABLE_CURSOR`, `ENABLE_ANTIGRAVITY`, `ENABLE_ANTHROPIC_API`, `ENABLE_OPENAI_API`, `ENABLE_GEMINI_API` (all `true`), `ENABLE_GEMINI_CLI` (`false`). A disabled card is not polled.
- **Unreachable cards:** `HIDE_UNREACHABLE=true` (default) hides cards that returned no data — error, unauthorized, unavailable or skipped (for example an expired API key or a CLI that is not installed). The header shows how many are hidden; hover for the reasons. `/api/snapshot` still returns every card.

Probe models (override in `.env`):

| Variable | Default |
|----------|---------|
| `OPENAI_PROBE_MODEL` | `gpt-4o-mini` |
| `ANTHROPIC_PROBE_MODEL` | `claude-haiku-4-5` |
| `GEMINI_PROBE_MODEL` | `gemini-3.8-flash` |

Each API probe uses a small completion (~16 tokens) to read **response headers** (RPM/TPM remaining). That is the only supported way to get live limits without an **Admin API key**.

## How to fetch properly (per provider)

| Provider | What this app does | What you must fix externally |
|----------|-------------------|------------------------------|
| **OpenAI** | Probe → `x-ratelimit-*` on success; on `credit_balance_exhausted` shows **degraded** + billing row | Add prepaid credits at [billing settings](https://platform.openai.com/settings/organization/billing/). No probe can succeed with $0 balance. Optional later: `OPENAI_ADMIN_KEY` for usage/cost APIs (no RPM remaining). |
| **Anthropic** | Probe with `claude-haiku-4-5` (fallback list in code) → `anthropic-ratelimit-*` headers | Standard key has **no** “quota remaining” REST API; headers need a successful probe. Optional: Admin key + `GET /v1/organizations/rate_limits` for configured caps. |
| **Gemini API** | `generateContent` on `gemini-3.8-flash` (fallbacks if retired) | On success Google does **not** return remaining RPM/RPD in headers; 429 gives retry hints. Set `GOOGLE_API_KEY` from AI Studio. |
| **Antigravity** (CLI scope) | `agy -p /usage --output-format json` | Install/sign in to Antigravity CLI; same subscription Google now points consumers to instead of Gemini CLI Code Assist. |
| **Gemini CLI** (legacy, off by default) | Old OAuth → Cloud Code quota RPC | **Do not use** `gemini auth login` for individuals — Google reports the client is unsupported; use Antigravity instead. |
| **Cursor** | Reads IDE token from `state.vscdb` → `GET /api/usage-summary` | Stay logged into Cursor; no API key. Shows plan % and included units. |

After changing `.env` or code, run `run.cmd` to restart the app, then click **Refresh**. If “Updated” is old, the page may show stale errors.

```powershell
# Quick check without the browser or tray app
.\.venv\Scripts\python.exe -m app.cli
.\.venv\Scripts\python.exe -m app.cli --json

# Same reading from a running dashboard
curl http://127.0.0.1:8790/api/snapshot
```

`python -m app.cli` polls the subscription collectors once and prints a table. It does not start the tray app. API and credit cards stay **on demand** unless you pass `--probe <surface>` (that check uses tokens).

## Security

- Binds to **127.0.0.1** only. Do not expose this app on a network.
- Never commit `.env` (contains API keys and may touch Cursor session material).

## Risks

- Probe requests cost tokens and count toward RPM.
- Cursor and Gemini CLI quota endpoints are undocumented and may change.
- Reading Cursor `state.vscdb` while the IDE is open can occasionally fail; retry refresh.

## Tests

```powershell
python -m pytest tests/ -q
```
