import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from app.config import Settings
from app.models.quota import DashboardSnapshot, ProviderSnapshot, ProviderStatus, QuotaMetric
from app.providers import API_ADAPTERS, CREDIT_ADAPTERS, CLI_ADAPTERS
from app.services.aggregator import refresh_snapshot


def test_passive_refresh_and_single_explicit_probe(monkeypatch):
    settings = Settings(_env_file=None, quota_scope="all", openai_api_key="fake")
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS + CLI_ADAPTERS:
        provider, surface = adapter.provider_id.split(".")
        response = ProviderSnapshot(provider=provider, surface=surface, status="ok")
        monkeypatch.setattr(adapter, "fetch", AsyncMock(return_value=response))

    snap = asyncio.run(refresh_snapshot(settings))
    assert len(snap.providers) == 8
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS:
        adapter.fetch.assert_not_called()
    for adapter in CLI_ADAPTERS:
        adapter.fetch.assert_awaited_once()
    api = next(p for p in snap.providers if p.surface == "openai_api")
    assert api.status.value == "on_demand"

    updated = asyncio.run(refresh_snapshot(settings, snap, probe="openai_api"))
    assert next(p for p in updated.providers if p.surface == "openai_api").status == "ok"
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS:
        assert adapter.fetch.await_count == int(adapter.provider_id == "openai.openai_api")
    for adapter in CLI_ADAPTERS:
        adapter.fetch.assert_awaited_once()


def test_disabled_probes_stay_disabled(monkeypatch):
    settings = Settings(_env_file=None, quota_scope="api", probe_enabled=False)
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS:
        monkeypatch.setattr(adapter, "fetch", AsyncMock())
    snap = asyncio.run(refresh_snapshot(settings, probe="anthropic_api_credits"))
    assert all(p.status == ProviderStatus.SKIPPED for p in snap.providers)
    for adapter in API_ADAPTERS + CREDIT_ADAPTERS:
        adapter.fetch.assert_not_called()


def test_recent_reading_is_stale_on_failure_then_expires(monkeypatch):
    adapter = CLI_ADAPTERS[0]
    settings = Settings(_env_file=None)
    old = ProviderSnapshot(
        provider="anthropic", surface="claude_subscription", status="blocked",
        metrics=[QuotaMetric(name="week_all_models", remaining_percent=0)],
    )
    monkeypatch.setattr(adapter, "fetch", AsyncMock(side_effect=TimeoutError("private detail")))
    with patch("app.services.aggregator.adapters_for_settings", return_value=[adapter]):
        snap = asyncio.run(refresh_snapshot(settings, DashboardSnapshot(providers=[old])))
        stale = snap.providers[0]
        assert stale.status.value == "stale"
        assert stale.fetched_at == old.fetched_at and stale.metrics == old.metrics
        assert "private detail" not in stale.message
        stale.fetched_at = datetime.utcnow() - timedelta(hours=1)
        failed = asyncio.run(refresh_snapshot(settings, snap)).providers[0]
        assert failed.surface == old.surface and failed.status == ProviderStatus.ERROR
        assert not failed.metrics


def test_idle_poll_waits_for_a_reader(monkeypatch):
    from app import main
    from app.state import AppState

    state = AppState()
    monkeypatch.setattr(main, "app_state", state)
    refresh = AsyncMock(return_value=DashboardSnapshot(providers=[]))
    monkeypatch.setattr(main, "refresh_snapshot", refresh)

    async def exercise():
        async with main.lifespan(main.app):
            await asyncio.sleep(0)
            refresh.assert_awaited_once()
            await main.api_snapshot()
            assert not state.refresh_requested.is_set()
            state.last_refresh = datetime.utcnow() - timedelta(days=1)
            await asyncio.sleep(0)
            refresh.assert_awaited_once()
            await main.api_snapshot()
            await main.api_snapshot()
            await asyncio.sleep(0)
            assert refresh.await_count == 2

    asyncio.run(exercise())
