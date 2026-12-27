import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.config import Settings
from app.models.quota import MetricWindow, ProviderStatus
from app.providers import grok_adapter
from app.providers.grok_adapter import GrokAdapter, parse_usage

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
SAMPLE = {
    "status": "ok",
    "plan": "Plus",
    "period": "weekly",
    "usedPercent": 40.5,
    "resetsAt": "2030-01-06T12:00:00Z",
    "payAsYouGo": {"mode": "unlimited", "usedCents": 125},
    "partialFailure": None,
}


def _parse(**changes):
    return parse_usage(json.dumps({**SAMPLE, **changes}), NOW)


def _fetch(code: int = 0, stdout: bytes = b"", stderr: bytes = b"", **proc_attrs):
    proc = Mock(returncode=code, communicate=AsyncMock(return_value=(stdout, stderr)), wait=AsyncMock())
    proc.configure_mock(**proc_attrs)
    settings = Settings(_env_file=None, grok_command="grok-test")
    with patch("asyncio.create_subprocess_exec", return_value=proc) as spawn, \
            patch("app.util.local_cli._kill_tree", AsyncMock()):
        return asyncio.run(GrokAdapter().fetch(None, settings)), spawn, proc


def test_weekly_limit():
    snap = _parse()
    assert snap.card_id == GrokAdapter.provider_id
    assert snap.status == ProviderStatus.OK
    assert snap.message == "Cursor / Grok plan: Plus · pay-as-you-go: unlimited, $1.25 used"
    [metric] = snap.metrics
    assert metric.name == "weekly_limit"
    assert metric.window == MetricWindow.WEEKLY
    assert metric.used_percent == 40.5
    assert metric.remaining_percent == 59.5
    assert metric.resets_at == "2030-01-06T12:00:00Z"


def test_unknown_period_is_kept_as_label():
    [metric] = _parse(period="fortnightly").metrics
    assert metric.window == MetricWindow.UNKNOWN
    assert metric.window_label == "Fortnightly"


@pytest.mark.parametrize(
    ("used", "mode", "expected"),
    [
        (90, "off", ProviderStatus.DEGRADED),
        (100, "off", ProviderStatus.BLOCKED),
        (100, "unlimited", ProviderStatus.DEGRADED),
    ],
)
def test_status_near_and_at_the_limit(used, mode, expected):
    assert _parse(usedPercent=used, payAsYouGo={"mode": mode}).status == expected


def test_partial_failure_is_flagged():
    snap = _parse(partialFailure={"part": "payAsYouGo"})
    assert snap.status == ProviderStatus.PARTIAL
    assert "missing" in snap.message


@pytest.mark.parametrize("used", [None, True, "40", float("nan")])
def test_unusable_percent_is_not_zero(used):
    snap = _parse(usedPercent=used)
    assert snap.status == ProviderStatus.UNAVAILABLE
    assert snap.metrics == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("Usage limits are managed by your team.\n", "Usage limits are managed by your team"),
        ("something else", "grok usage returned no JSON"),
        ("", "grok usage returned no JSON"),
    ],
)
def test_output_that_is_not_json(text, message):
    snap = parse_usage(text, NOW)
    assert snap.status == ProviderStatus.UNAVAILABLE
    assert snap.message == message


def test_fetch_runs_only_the_usage_command():
    snap, spawn, _proc = _fetch(stdout=json.dumps(SAMPLE).encode())
    assert snap.status == ProviderStatus.OK
    assert spawn.call_args.args == ("grok-test", "usage", "--json")


def test_signed_out():
    snap, _spawn, _proc = _fetch(1, stderr=b"You are not signed in.")
    assert snap.status == ProviderStatus.UNAUTHORIZED


def test_other_failure_does_not_show_cli_text():
    snap, _spawn, _proc = _fetch(1, stderr=b"failed for someone@example.com")
    assert snap.status == ProviderStatus.ERROR
    assert "example.com" not in snap.message


def test_timeout_reaps_process():
    snap, _spawn, proc = _fetch(None, communicate=AsyncMock(side_effect=TimeoutError))
    assert snap.status == ProviderStatus.ERROR
    proc.kill.assert_called_once()
    proc.wait.assert_awaited_once()


def test_not_installed(monkeypatch):
    monkeypatch.setattr(grok_adapter, "resolve_cli", lambda _name: None)
    snap = asyncio.run(GrokAdapter().fetch(None, Settings(_env_file=None)))
    assert snap.status == ProviderStatus.SKIPPED
