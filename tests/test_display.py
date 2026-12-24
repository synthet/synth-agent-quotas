from app.main import _fmt_reset
from app.providers.codex_adapter import _window_text


def test_iso_resets_are_human_readable_utc():
    assert _fmt_reset("2026-11-12T18:53:17+00:00") == "Nov 12, 18:53 UTC"
    assert _fmt_reset("2026-12-01T00:00:00.000Z") == "Dec 1, 00:00 UTC"
    assert _fmt_reset("2026-11-14T06:26:55Z") == "Nov 14, 06:26 UTC"


def test_non_iso_resets_pass_through():
    text = "Nov 18, 10:59pm (America/Chicago)"
    assert _fmt_reset(text) == text


def test_codex_window_minutes_read_as_hours_and_days():
    assert _window_text(300) == "5-hour"
    assert _window_text(10080) == "7-day"
    assert _window_text(45) == "45-minute"


def test_on_demand_and_stale_cards(monkeypatch):
    from datetime import datetime

    from app import main
    from app.config import Settings
    from app.models.quota import DashboardSnapshot, ProviderSnapshot
    from app.state import AppState

    state = AppState()
    state.last_refresh = datetime.utcnow()
    state.snapshot = DashboardSnapshot(providers=[
        ProviderSnapshot(provider="anthropic", surface="anthropic_api_credits", status="on_demand"),
        ProviderSnapshot(provider="openai", surface="chatgpt_codex", status="stale"),
    ])
    monkeypatch.setattr(main, "app_state", state)
    monkeypatch.setattr(main, "get_settings", lambda: Settings(_env_file=None))
    html = main.jinja_env.get_template("dashboard.html").render(main._template_context(None))
    assert 'data-probe="anthropic_api_credits"' in html and "uses tokens" in html
    assert "platform.claude.com/spending/billing" in html
    assert 'data-attention="0"' in html and 'data-attention="1"' in html
    assert "Stale" in html and "Last reading" in html
    assert "unpkg.com" not in html
