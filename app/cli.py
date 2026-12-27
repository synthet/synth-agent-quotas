"""One-shot quota check for agents and terminals. Does not start the dashboard."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone

from app.config import get_settings
from app.http import create_client
from app.models.quota import DashboardSnapshot, ProviderSnapshot, ProviderStatus, QuotaMetric
from app.providers import adapters_for_settings, sort_provider_snapshots

PROBE_SURFACES = frozenset({
    "anthropic_api",
    "anthropic_api_credits",
    "gemini_api",
    "openai_api",
})
PROBE_MESSAGES = {
    "anthropic_api_credits": "Check billing for the balance. A one-token ant request tests access only.",
    "anthropic_api": "A Messages request samples request and token limits from response headers.",
    "openai_api": "A Responses request samples request and token limits from response headers.",
    "gemini_api": "View quotas in AI Studio. An API request checks availability only.",
}


def _fmt_percent(val: float | None) -> str:
    if val is None:
        return "—"
    if val == int(val):
        return f"{int(val)}%"
    return f"{val:.1f}%"


def _fmt_reset(val: str | None) -> str:
    if not val:
        return "—"
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return val
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return f"{dt:%b} {dt.day}, {dt:%H:%M} UTC"


def _fmt_amount(metric: QuotaMetric) -> tuple[str, str]:
    if metric.used_percent is not None or metric.remaining_percent is not None:
        return _fmt_percent(metric.used_percent), _fmt_percent(metric.remaining_percent)
    used = "—" if metric.used is None else str(int(metric.used) if metric.used == int(metric.used) else metric.used)
    left = "—" if metric.remaining is None else str(
        int(metric.remaining) if metric.remaining == int(metric.remaining) else metric.remaining
    )
    return used, left


def format_table(snapshot: DashboardSnapshot) -> str:
    rows = [("card", "status", "metric", "window", "used", "left", "reset")]
    for provider in snapshot.providers:
        card = provider.surface.value if provider.surface else provider.provider
        status = provider.status.value
        if not provider.metrics:
            rows.append((card, status, "—", "—", "—", "—", "—"))
            continue
        for metric in provider.metrics:
            used, left = _fmt_amount(metric)
            window = metric.window_label or metric.window.value
            rows.append((card, status, metric.name, window, used, left, _fmt_reset(metric.resets_at)))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = []
    for i, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[j]) for j, cell in enumerate(row)))
        if i == 0:
            lines.append("  ".join("-" * widths[j] for j in range(len(widths))))
    notes = [
        f"{p.surface.value if p.surface else p.provider}: {p.message}" for p in snapshot.providers if p.message
    ]
    if notes:
        lines += ["", *notes]
    return "\n".join(lines) + "\n"


async def collect_snapshot(*, probe: str | None = None) -> DashboardSnapshot:
    settings = get_settings()
    adapters = adapters_for_settings(settings)

    async def collect(adapter, client):
        surface = adapter.provider_id.split(".")[-1]
        provider = adapter.provider_id.split(".")[0]
        if surface in PROBE_SURFACES and probe != surface:
            return ProviderSnapshot(
                provider=provider,
                surface=surface,
                status=ProviderStatus.ON_DEMAND,
                message=PROBE_MESSAGES[surface],
            )
        if probe and surface not in PROBE_SURFACES:
            return None
        try:
            async with asyncio.timeout(120):
                return await adapter.fetch(client, settings)
        except TimeoutError:
            return ProviderSnapshot(
                provider=provider,
                surface=surface,
                status=ProviderStatus.ERROR,
                message="Quota check timed out",
            )
        except Exception as exc:
            return ProviderSnapshot(
                provider=provider,
                surface=surface,
                status=ProviderStatus.ERROR,
                message=f"Quota check failed ({type(exc).__name__})",
            )

    async with create_client() as client:
        results = await asyncio.gather(*(collect(adapter, client) for adapter in adapters))
    return DashboardSnapshot(providers=sort_provider_snapshots([p for p in results if p is not None]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read current AI subscription quotas without starting the dashboard.",
    )
    parser.add_argument("--json", action="store_true", help="Print the snapshot as JSON")
    parser.add_argument(
        "--probe",
        choices=sorted(PROBE_SURFACES),
        help="Run one billable API/credit check (uses tokens)",
    )
    args = parser.parse_args(argv)
    snapshot = asyncio.run(collect_snapshot(probe=args.probe))
    if args.json:
        json.dump(snapshot.model_dump(mode="json"), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        # Messages can hold characters that the Windows console code page lacks.
        sys.stdout.reconfigure(errors="replace")
        sys.stdout.write(format_table(snapshot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
