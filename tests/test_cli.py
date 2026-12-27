import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from app.models.quota import (
    DashboardSnapshot,
    MetricWindow,
    ProviderSnapshot,
    ProviderStatus,
    QuotaMetric,
    QuotaSurface,
)


def _sample_snapshot() -> DashboardSnapshot:
    return DashboardSnapshot(
        fetched_at=datetime(2026, 12, 20, 18, 56, tzinfo=timezone.utc),
        providers=[
            ProviderSnapshot(
                provider="anthropic",
                surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
                status=ProviderStatus.BLOCKED,
                message="Claude Code subscription",
                metrics=[
                    QuotaMetric(
                        name="week_all_models",
                        window=MetricWindow.WEEKLY,
                        window_label="Weekly (all_models)",
                        used_percent=100.0,
                        remaining_percent=0.0,
                        resets_at="Dec 23, 11pm (America/Chicago)",
                    )
                ],
            ),
            ProviderSnapshot(
                provider="openai",
                surface=QuotaSurface.CHATGPT_CODEX,
                status=ProviderStatus.OK,
                message="ChatGPT/Codex plan: plus",
                metrics=[
                    QuotaMetric(
                        name="weekly",
                        window=MetricWindow.WEEKLY,
                        window_label="7-day",
                        used_percent=32.0,
                        remaining_percent=68.0,
                        resets_at="2026-12-26T21:59:56+00:00",
                    )
                ],
            ),
            ProviderSnapshot(
                provider="anthropic",
                surface=QuotaSurface.ANTHROPIC_API,
                status=ProviderStatus.ON_DEMAND,
                message="A Messages request samples request and token limits from response headers.",
            ),
        ],
    )


def test_table_shows_used_left_and_reset(capsys, monkeypatch):
    from app import cli

    monkeypatch.setattr(cli, "collect_snapshot", AsyncMock(return_value=_sample_snapshot()))
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "claude_subscription" in out
    assert "week_all_models" in out
    assert "blocked" in out
    assert "100%" in out
    assert "0%" in out
    assert "Dec 23, 11pm (America/Chicago)" in out
    assert "chatgpt_codex" in out
    assert "weekly" in out
    assert "68%" in out
    assert "Dec 26, 21:59 UTC" in out
    assert "on_demand" in out


def test_table_lists_plan_and_messages_below_the_rows():
    from app.cli import format_table

    lines = format_table(_sample_snapshot()).splitlines()
    notes = lines[lines.index("") + 1:]
    assert "chatgpt_codex: ChatGPT/Codex plan: plus" in notes
    assert len(notes) == 3


def test_table_survives_a_narrow_console_encoding(monkeypatch):
    import io
    import sys

    from app import cli

    snap = _sample_snapshot()
    snap.providers[0].message = "limit → reset"
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="cp1251"))
    monkeypatch.setattr(cli, "collect_snapshot", AsyncMock(return_value=snap))
    assert cli.main([]) == 0
    sys.stdout.flush()
    assert b"limit ? reset" in out.getvalue()


def test_json_flag_prints_snapshot(capsys, monkeypatch):
    from app import cli

    monkeypatch.setattr(cli, "collect_snapshot", AsyncMock(return_value=_sample_snapshot()))
    assert cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    surfaces = [p["surface"] for p in payload["providers"]]
    assert surfaces == ["claude_subscription", "chatgpt_codex", "anthropic_api"]
    week = payload["providers"][0]["metrics"][0]
    assert week["remaining_percent"] == 0.0


def test_default_collect_does_not_probe(monkeypatch):
    from app import cli

    collect = AsyncMock(return_value=_sample_snapshot())
    monkeypatch.setattr(cli, "collect_snapshot", collect)
    assert cli.main([]) == 0
    collect.assert_awaited_once_with(probe=None)


def test_probe_flag_selects_one_api_surface(monkeypatch):
    from app import cli

    collect = AsyncMock(return_value=_sample_snapshot())
    monkeypatch.setattr(cli, "collect_snapshot", collect)
    assert cli.main(["--probe", "openai_api"]) == 0
    collect.assert_awaited_once_with(probe="openai_api")


def test_cli_does_not_depend_on_aggregator_probe_api():
    from pathlib import Path

    text = Path(__file__).resolve().parents[1].joinpath("app", "cli.py").read_text(encoding="utf-8")
    assert "aggregator" not in text


def test_collect_snapshot_skips_api_adapters_unless_probed(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from app.config import Settings
    from app.models.quota import ProviderSnapshot
    from app.providers import API_ADAPTERS, CLI_ADAPTERS, CREDIT_ADAPTERS
    from app import cli

    settings = Settings(_env_file=None, quota_scope="all")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    for adapter in CLI_ADAPTERS + API_ADAPTERS + CREDIT_ADAPTERS:
        provider, surface = adapter.provider_id.split(".")
        monkeypatch.setattr(
            adapter,
            "fetch",
            AsyncMock(return_value=ProviderSnapshot(provider=provider, surface=surface, status="ok")),
        )

    snap = asyncio.run(cli.collect_snapshot())
    surfaces = {p.surface.value for p in snap.providers}
    assert "chatgpt_codex" in surfaces
    api = next(p for p in snap.providers if p.surface and p.surface.value == "openai_api")
    assert api.status.value == "on_demand"
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS:
        adapter.fetch.assert_not_called()
    for adapter in CLI_ADAPTERS:
        adapter.fetch.assert_awaited_once()

    asyncio.run(cli.collect_snapshot(probe="openai_api"))
    openai = next(a for a in API_ADAPTERS if a.provider_id == "openai.openai_api")
    openai.fetch.assert_awaited_once()
    for adapter in CLI_ADAPTERS:
        adapter.fetch.assert_awaited_once()
