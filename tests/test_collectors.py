import asyncio
import json
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from app.config import Settings
from app.providers.antigravity_adapter import AntigravityAdapter
from app.providers.claude_subscription_adapter import _parse_bridge_file, _run_claude_usage
from app.providers.codex_adapter import CodexSubscriptionAdapter
from app.providers.gemini_api_adapter import GeminiApiAdapter
from app.util.codex_app_server import read_rate_limits


def test_bridge_preserves_zero_and_skips_malformed_or_expired_windows(tmp_path):
    bridge = tmp_path / "limits.json"
    bridge.write_text(json.dumps({"rate_limits": {
        "five_hour": {"used_percentage": 0},
        "seven_day": {"used_percentage": 100, "resets_at": 123},
    }}))
    assert [(m.name, m.remaining_percent) for m in _parse_bridge_file(bridge)] == [("five_hour", 100)]
    bridge.write_text('{"seven_day":{"used_percentage":"nan"}}')
    assert _parse_bridge_file(bridge) == []


def test_claude_timeout_reaps_process():
    proc = Mock(returncode=None, wait=AsyncMock())
    proc.communicate = AsyncMock(side_effect=TimeoutError)
    with patch("asyncio.create_subprocess_exec", return_value=proc), \
            patch("app.util.local_cli._kill_tree", AsyncMock()):
        assert asyncio.run(_run_claude_usage("claude", 1)) == (None, "timed out")
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


def test_codex_silent_server_has_a_deadline():
    proc = Mock(returncode=None, wait=AsyncMock())
    proc.stdin.drain = AsyncMock()
    proc.stdout.readline = asyncio.Event().wait
    with patch("app.util.codex_app_server.resolve_cli", return_value="codex"), \
            patch("asyncio.create_subprocess_exec", return_value=proc), \
            patch("app.util.local_cli._kill_tree", AsyncMock()), \
            patch("subprocess.Popen", side_effect=AssertionError("blocking subprocess")):
        with pytest.raises(TimeoutError):
            asyncio.run(read_rate_limits(0.05))
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


def test_agy_uses_machine_readable_usage():
    bucket = {"id": "gemini-weekly", "remaining_fraction": 0.5, "window": "weekly"}
    payload = {"command": {"data": {"groups": [{"name": "Gemini", "buckets": [bucket]}]}}}
    proc = Mock(returncode=0, communicate=AsyncMock(return_value=(json.dumps(payload).encode(), b"")))
    settings = Settings(_env_file=None, antigravity_command="agy")
    with patch("asyncio.create_subprocess_exec", return_value=proc) as spawn, \
            patch("subprocess.run", side_effect=AssertionError("blocking subprocess")):
        snap = asyncio.run(AntigravityAdapter().fetch(None, settings))
    assert spawn.call_args.args == ("agy", "usage", "--json")
    assert snap.metrics[0].remaining_percent == 50


def test_bridge_keeps_fixed_usage_command(tmp_path):
    exe = str(tmp_path / "host_cli.py")
    proc = Mock(returncode=0, communicate=AsyncMock(return_value=(b"{}", b"")))
    with patch("asyncio.create_subprocess_exec", return_value=proc) as spawn:
        asyncio.run(_run_claude_usage(exe, 1))
        asyncio.run(AntigravityAdapter().fetch(None, Settings(_env_file=None, antigravity_command=exe)))
    assert [call.args for call in spawn.call_args_list] == [
        (exe, "-p", "/usage", "--output-format", "json"),
    ] * 2


def test_gemini_uses_header_and_reports_retry_without_guessing_quota():
    client = AsyncMock()
    client.post.return_value = httpx.Response(429, json={"error": {"details": [{"retryDelay": "7s"}]}})
    settings = Settings(_env_file=None, google_api_key="test-only")
    snap = asyncio.run(GeminiApiAdapter().fetch(client, settings))
    assert "test-only" not in client.post.call_args.args[0]
    assert client.post.call_args.kwargs["headers"]["x-goog-api-key"] == "test-only"
    assert not snap.metrics and "7s" in snap.message


def test_codex_uses_reported_duration_and_distinct_pools():
    general = {"limitId": "codex", "primary": {"usedPercent": 25, "windowDurationMins": 10080}}
    extra = {"primary": {"usedPercent": 42, "windowDurationMins": 15}}
    response = {"rateLimits": general, "rateLimitsByLimitId": {"codex": general, "other": extra}}
    with patch("app.providers.codex_adapter.read_rate_limits", return_value=response):
        snap = asyncio.run(CodexSubscriptionAdapter().fetch(None, Settings(_env_file=None)))
    assert [(m.name, m.window_label, m.remaining_percent) for m in snap.metrics] == [
        ("weekly", "7-day", 75),
        ("other:primary", "15-minute", 58),
    ]


def test_partial_claude_cache_does_not_hide_weekly_limit(tmp_path, monkeypatch):
    from pathlib import Path

    from app.providers.claude_subscription_adapter import ClaudeSubscriptionAdapter

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cache = tmp_path / ".claude" / "rate-limits.json"
    cache.parent.mkdir()
    cache.write_text('{"five_hour":{"used_percentage":0}}')
    usage = "Current week (all models): 100% used · day 4 of 7"
    with patch("app.providers.claude_subscription_adapter._run_claude_usage", return_value=(usage, "")):
        settings = Settings(_env_file=None, claude_command="claude")
        snap = asyncio.run(ClaudeSubscriptionAdapter().fetch(None, settings))
    assert snap.status == "blocked"
    assert {m.name for m in snap.metrics} == {"week_all_models", "five_hour"}
