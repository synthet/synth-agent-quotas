<img src="assets/icon-256.png" width="96" height="96" alt="Synth Agent Quotas icon">

# Synth Agent Quotas

Local FastAPI dashboard that shows current rate limits and usage pools across AI providers.

Docs:

- [Four providers only (default scope)](docs/ai-quotas-four-providers.md)
- [Full fetching design (surfaces + API)](docs/ai-quotas-fetching-design.md)

## Scope (`QUOTA_SCOPE` in `.env`)

| Value | Cards |
|-------|------------------|
| **`cli`** (default) | **Claude**, **Codex**, **Cursor**, **Cursor / Grok**, **Antigravity**, plus an optional Claude API access check |
| `api` | OpenAI, Anthropic, Gemini API (inference probes + headers), plus the credit check |
| `all` | Every adapter |

## CLI collectors (default scope)

| Card | Method |
|------|--------|
| **Codex** (ChatGPT subscription) | [Codex app server](https://developers.openai.com/codex/app-server/) → `account/rateLimits/read` |
| **Cursor** | Local auth → `GET cursor.com/api/usage-summary` |
| **Cursor / Grok** | `grok usage --json` — the plan limit from the signed-in Grok CLI (`grok login`), no model call. Separate from the **Cursor** card, which needs the IDE session |
| **Claude** (subscription) | Fresh [status line](https://code.claude.com/docs/en/statusline) cache when available, otherwise `claude -p /usage` |
| **Antigravity** | [`agy usage --json`](https://antigravity.google/docs/cli/commands/usage/) |
| **Claude API credits** | signed-in `ant` — one-token probe (`ANTHROPIC_API_KEY` is unset for that child) |

**Google consumer quota:** use **Antigravity** (`agy`), not Gemini CLI. Google has ended Code Assist sign-in for individuals on `gemini auth login` — migrate per [antigravity.google](https://antigravity.google). The optional `ENABLE_GEMINI_CLI=true` legacy card is only for old OAuth sessions and is not recommended.

The Claude API credits card links to [Claude billing](https://platform.claude.com/spending/billing). A successful signed-in `ant` check only confirms that the request was accepted. It cannot report the balance or the Claude Code subscription quota.

## Setup

Python 3.11 or newer, plus the signed-in CLIs on this PC. Start the dashboard from the **AI Quotas** desktop shortcut, or:

```powershell
cd <projects-root>\synth-agent-quotas
copy .env.example .env
.\run.cmd
```

`run.cmd` checks the Python version first. If `.venv` was made with an older Python or has no working Windows Python, it stops and changes nothing: rename or delete `.venv`, then run it again. Otherwise it installs what is missing, restarts the app, and leaves it running in the system tray with no window. The dashboard is served at http://127.0.0.1:8790.

Click the tray icon to open the dashboard. Right-click it and choose **Quit** to stop. Starting the shortcut while the app is running opens the dashboard. Logs are in `%LOCALAPPDATA%\AI Quotas\ai-quotas.log`.

To make the desktop shortcut start without a console, run `scripts\install-shortcut.ps1` once.

Claude, Codex, Grok, and Antigravity are those installed CLIs. Cursor is read from the signed-in IDE session. API keys in `.env` are used only when `QUOTA_SCOPE` is `api` or `all`.

## Refresh behavior

The tray reads subscription quotas once at startup. After that, a visible dashboard or a snapshot reader requests a new reading when the previous one is at least `PROBE_INTERVAL_SEC` old (default 300 seconds, minimum 30). A read returns the current snapshot while the update runs. **Refresh** updates subscriptions immediately. If a collector fails, the last reading can remain visible with a **Stale** badge and its original time for up to 15 minutes at refresh time.

**Run check · uses tokens** sends a potentially billable request only for that card. Ordinary refreshes never run API inference probes. Results are timestamped and return to **On demand** on the next refresh after one interval. Set `PROBE_ENABLED=false` to disable these checks. For automation, `POST /api/refresh` refreshes subscriptions by default. Supplying the `X-Quota-Probe` header with one enabled API surface selects just that check.

## Configuration

Settings are read from `.env` (git-ignored). [`config.example.env`](config.example.env) lists every setting with its default.

- **Cards:** `QUOTA_SCOPE` picks the set; each card also has its own switch — `ENABLE_CLAUDE_SUBSCRIPTION`, `ENABLE_ANTHROPIC_API_CREDITS`, `ENABLE_CHATGPT_CODEX`, `ENABLE_CURSOR`, `ENABLE_GROK`, `ENABLE_ANTIGRAVITY`, `ENABLE_ANTHROPIC_API`, `ENABLE_OPENAI_API`, `ENABLE_GEMINI_API` (all `true`), `ENABLE_GEMINI_CLI` (`false`). A disabled card is not polled.
- **Unreachable cards:** `HIDE_UNREACHABLE=true` (default) hides cards that returned no data — error, unauthorized, unavailable or skipped (for example an expired API key or a CLI that is not installed). The header shows how many are hidden; hover for the reasons. `/api/snapshot` still returns every card.

Probe models (override in `.env`):

| Variable | Default |
|----------|---------|
| `OPENAI_PROBE_MODEL` | `gpt-4o-mini` |
| `ANTHROPIC_PROBE_MODEL` | `claude-haiku-4-5` |
| `GEMINI_PROBE_MODEL` | `gemini-3.8-flash` |

## API readings

| Card | Source |
|------|--------|
| OpenAI | [Response headers](https://developers.openai.com/api/docs/guides/rate-limits) from a small Responses request. API billing is separate from Codex. |
| Anthropic | [Response headers](https://platform.claude.com/docs/en/api/rate-limits) from a Messages request capped at one output token. |
| Gemini | [AI Studio](https://aistudio.google.com/rate-limit) shows the active limits. A one-token check can report a retry delay on HTTP 429. |
| Claude API credits | The signed-in `ant` profile can differ from the API key in `.env`. Neither an accepted request nor a billing error establishes a percentage remaining. |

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
