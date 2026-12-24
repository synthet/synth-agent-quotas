import asyncio
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.http import create_client
from app.models.quota import DashboardSnapshot, ProviderSnapshot, ProviderStatus
from app.providers import API_ADAPTERS, CREDIT_ADAPTERS, adapters_for_settings, sort_provider_snapshots
from app.providers.claude_subscription_adapter import merge_limits

PROBE_SURFACES = {a.provider_id.split(".")[-1] for a in API_ADAPTERS + CREDIT_ADAPTERS}
PROBE_MESSAGES = {
    "anthropic_api_credits": "Check billing for the balance. A one-token ant request tests access only.",
    "anthropic_api": "A Messages request samples request and token limits from response headers.",
    "openai_api": "A Responses request samples request and token limits from response headers.",
    "gemini_api": "View quotas in AI Studio. An API request checks availability only.",
}
MAX_STALE = timedelta(minutes=15)


def _age(snapshot: ProviderSnapshot) -> timedelta:
    fetched = snapshot.fetched_at
    return datetime.now(timezone.utc) - (fetched if fetched.tzinfo else fetched.replace(tzinfo=timezone.utc))


async def refresh_snapshot(
    settings: Settings, previous: DashboardSnapshot | None = None, *, probe: str | None = None,
) -> DashboardSnapshot:
    """Refresh subscriptions or run one explicitly requested inference probe."""
    old = {p.surface: p for p in previous.providers} if previous else {}

    async def collect(adapter):
        surface = adapter.provider_id.split(".")[-1]
        provider = adapter.provider_id.split(".")[0]
        last = old.get(surface)

        def notice(status, message):
            return ProviderSnapshot(provider=provider, surface=surface, status=status, message=message)

        if surface in PROBE_SURFACES:
            if not settings.probe_enabled:
                return notice(ProviderStatus.SKIPPED, "Probes disabled (PROBE_ENABLED=false)")
            if probe != surface:
                if last and _age(last) < timedelta(seconds=max(30, settings.probe_interval_sec)):
                    return last
                return notice(ProviderStatus.ON_DEMAND, PROBE_MESSAGES[surface])
        elif probe:
            return last

        try:
            async with asyncio.timeout(120):
                result = await adapter.fetch(client, settings)
        except TimeoutError:
            result = notice(ProviderStatus.ERROR, "Quota check timed out")
        except Exception as exc:
            # Exception text can contain request URLs or credentials.
            result = notice(ProviderStatus.ERROR, f"Quota check failed ({type(exc).__name__})")

        failed = result.status == ProviderStatus.ERROR and not result.metrics
        if last and result.incomplete and not last.incomplete:
            failed = True
        if failed and last and last.metrics and _age(last) < MAX_STALE:
            update = {
                "status": ProviderStatus.STALE,
                "message": "Refresh failed. Showing the last reading.",
            }
            if result.incomplete and result.fetched_at > last.fetched_at:
                update["metrics"] = merge_limits(result.metrics, last.metrics)
            return last.model_copy(update=update)
        return result

    # Building the client's TLS context can block the event loop on Windows.
    http_client = await asyncio.to_thread(create_client)
    async with http_client as client:
        results = await asyncio.gather(*(collect(a) for a in adapters_for_settings(settings)))
    return DashboardSnapshot(providers=sort_provider_snapshots([p for p in results if p is not None]))
