import asyncio
import json
import math
from datetime import datetime, timezone

import httpx

from app.config import Settings
from app.models.quota import (
    MetricSource,
    MetricWindow,
    ProviderSnapshot,
    ProviderStatus,
    QuotaMetric,
    QuotaSurface,
)
from app.providers.base import ProviderAdapter
from app.util.local_cli import communicate, resolve_cli, subprocess_kwargs

USAGE_ARGS = ("usage", "--json")
USAGE_TIMEOUT_SEC = 45

_WINDOWS = {
    "daily": MetricWindow.DAILY,
    "weekly": MetricWindow.WEEKLY,
    "monthly": MetricWindow.BILLING_MONTH,
}
_PAYG_OFF = {"", "off", "none", "disabled"}


def _snapshot(
    status: ProviderStatus,
    message: str,
    now: datetime,
    metrics: list[QuotaMetric] | None = None,
) -> ProviderSnapshot:
    return ProviderSnapshot(
        provider="xai",
        surface=QuotaSurface.GROK,
        status=status,
        message=message,
        fetched_at=now,
        metrics=metrics or [],
    )


def _percent(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _pay_as_you_go(data: dict) -> tuple[bool, str]:
    """Return (enabled, text for the card message)."""
    payg = data.get("payAsYouGo")
    if not isinstance(payg, dict):
        return False, ""
    mode = str(payg.get("mode") or "").strip().lower()
    if mode in _PAYG_OFF:
        return False, ""
    text = f"pay-as-you-go: {mode}"
    cents = _percent(payg.get("usedCents"))
    if cents is not None:
        text += f", ${cents / 100:.2f} used"
    return True, text


def parse_usage(stdout: str, now: datetime) -> ProviderSnapshot:
    """Turn `grok usage --json` output into a card. A missing percentage is never shown as 0%."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        # Team-metered accounts get a plain sentence with exit code 0.
        team = "managed by your team" in stdout.lower()
        message = "Usage limits are managed by your team" if team else "grok usage returned no JSON"
        return _snapshot(ProviderStatus.UNAVAILABLE, message, now)
    if not isinstance(data, dict):
        return _snapshot(ProviderStatus.ERROR, "Unexpected JSON from grok usage", now)

    used = _percent(data.get("usedPercent"))
    if used is None:
        return _snapshot(ProviderStatus.UNAVAILABLE, "grok usage reported no plan limit", now)

    period = str(data.get("period") or "").strip().lower()
    resets_at = data.get("resetsAt")
    left = max(0.0, 100.0 - used)
    metric = QuotaMetric(
        name=f"{period}_limit" if period else "plan_limit",
        surface=QuotaSurface.GROK,
        window=_WINDOWS.get(period, MetricWindow.UNKNOWN),
        window_label=period.capitalize() or None,
        used_percent=used,
        remaining_percent=left,
        unit="percent",
        resets_at=str(resets_at) if resets_at else None,
        source=MetricSource.OFFICIAL_LOCAL_CLI,
    )

    payg_on, payg_text = _pay_as_you_go(data)
    parts = [f"Cursor / Grok plan: {data.get('plan') or 'unknown'}"]
    if payg_text:
        parts.append(payg_text)
    partial = data.get("partialFailure")
    if partial:
        parts.append("some usage data is missing")

    if left <= 0:
        # Pay-as-you-go keeps the account working after the plan limit is spent.
        status = ProviderStatus.DEGRADED if payg_on else ProviderStatus.BLOCKED
    elif left < 15:
        status = ProviderStatus.DEGRADED
    elif partial:
        status = ProviderStatus.PARTIAL
    else:
        status = ProviderStatus.OK
    return _snapshot(status, " · ".join(parts), now, [metric])


class GrokAdapter(ProviderAdapter):
    provider_id = "xai.grok"

    async def fetch(self, client: httpx.AsyncClient, settings: Settings) -> ProviderSnapshot:
        now = datetime.now(timezone.utc)
        exe = settings.grok_command or resolve_cli("grok")
        if not exe:
            return _snapshot(ProviderStatus.SKIPPED, "Grok CLI (grok) not found on PATH", now)

        try:
            proc = await asyncio.create_subprocess_exec(
                exe, *USAGE_ARGS,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **subprocess_kwargs(),
            )
            stdout, stderr = await communicate(proc, USAGE_TIMEOUT_SEC)
        except TimeoutError:
            return _snapshot(ProviderStatus.ERROR, "grok usage timed out", now)

        if proc.returncode != 0:
            # CLI error text can hold account details, so the card shows fixed messages only.
            detail = (stderr + stdout).decode("utf-8", errors="replace").lower()
            if "not signed in" in detail or "not logged in" in detail:
                return _snapshot(ProviderStatus.UNAUTHORIZED, "Not signed in. Run `grok login`", now)
            return _snapshot(ProviderStatus.ERROR, "Grok could not read usage. Run `grok usage` to see why.", now)

        return parse_usage(stdout.decode("utf-8", errors="replace"), now)
