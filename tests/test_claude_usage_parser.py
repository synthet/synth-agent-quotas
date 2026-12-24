from app.models.quota import ProviderStatus
from app.providers.claude_subscription_adapter import (
    _empty_usage_message,
    _evaluate_status,
    _parse_usage_text,
)

SAMPLE = """You are currently using your subscription to power your Claude Code usage

Current session: 0% used
Current week (all models): 100% used · resets Oct 1, 12am (America/Chicago)
"""


def test_parse_claude_usage_text():
    metrics = _parse_usage_text(SAMPLE)
    names = {m.name for m in metrics}
    assert "session" in names
    assert "week_all_models" in names
    week = next(m for m in metrics if m.name == "week_all_models")
    assert week.used_percent == 100.0
    assert week.remaining_percent == 0.0


def test_exhausted_week_with_day_progress_alongside_fable():
    text = (
        "Current session: 0% used\n"
        "Current week (all models): 100% used · day 5 of 7 · resets Jan 9, 6am (UTC)\n"
        "Current week (Fable): 40% used · resets Jan 9, 6am (UTC)\n"
    )
    metrics = _parse_usage_text(text)
    assert [(m.name, m.remaining_percent) for m in metrics] == [
        ("session", 100.0),
        ("week_all_models", 0.0),
        ("week_fable", 60.0),
    ]
    assert metrics[1].resets_at == "Jan 9, 6am (UTC)"
    assert _evaluate_status(metrics) == ProviderStatus.BLOCKED


def test_parse_claude_usage_session_with_reset():
    text = (
        "Current session: 100% used · resets Oct 22, 11pm (America/Chicago)\n"
        "Current week (all models): 23% used · resets Oct 29, 12am (America/Chicago)\n"
    )
    metrics = _parse_usage_text(text)
    session = next(m for m in metrics if m.name == "session")
    assert session.used_percent == 100.0
    assert session.remaining_percent == 0.0
    assert session.resets_at == "Oct 22, 11pm (America/Chicago)"


def test_empty_usage_message_when_oauth_token_missing(tmp_path):
    (tmp_path / ".credentials.json").write_text(
        '{"claudeAiOauth":{"accessToken":"","subscriptionType":"pro"}}',
        encoding="utf-8",
    )
    message = _empty_usage_message(tmp_path)
    assert "not signed in" in message
