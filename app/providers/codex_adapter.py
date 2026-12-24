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
from app.util.codex_app_server import read_rate_limits


def _window_label(minutes: int | None) -> MetricWindow:
    if minutes == 300:
        return MetricWindow.FIVE_H
    if minutes == 10080:
        return MetricWindow.WEEKLY
    return MetricWindow.UNKNOWN


def _window_text(minutes: int) -> str:
    if minutes % 1440 == 0:
        return f"{minutes // 1440}-day"
    if minutes % 60 == 0:
        return f"{minutes // 60}-hour"
    return f"{minutes}-minute"


def _metric_from_window(
    slot: str,
    window: dict,
    prefix: str,
) -> QuotaMetric | None:
    used_pct = window.get("usedPercent")
    if used_pct is None:
        return None
    try:
        used = float(used_pct)
        mins = int(window.get("windowDurationMins") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not 0 <= used <= 100 or mins < 0:
        return None
    name = {300: "five_hour", 10080: "weekly"}.get(mins, slot)
    resets_at = None
    raw_reset = window.get("resetsAt")
    if raw_reset is not None:
        try:
            resets_at = datetime.fromtimestamp(int(raw_reset), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return QuotaMetric(
        name=prefix + name,
        surface=QuotaSurface.CHATGPT_CODEX,
        window=_window_label(mins),
        window_label=_window_text(mins) if mins else None,
        used_percent=used,
        remaining_percent=max(0.0, 100.0 - used),
        unit="percent",
        resets_at=resets_at,
        source=MetricSource.OFFICIAL_LOCAL_CLI,
    )


class CodexSubscriptionAdapter(ProviderAdapter):
    provider_id = "openai.chatgpt_codex"

    async def fetch(self, client: httpx.AsyncClient, settings: Settings) -> ProviderSnapshot:
        now = datetime.utcnow()
        try:
            result = await read_rate_limits()
        except FileNotFoundError:
            return ProviderSnapshot(
                provider="openai",
                surface=QuotaSurface.CHATGPT_CODEX,
                status=ProviderStatus.SKIPPED,
                message="Install Codex CLI and sign in (ChatGPT/Codex)",
                fetched_at=now,
            )
        except Exception as e:
            return ProviderSnapshot(
                provider="openai",
                surface=QuotaSurface.CHATGPT_CODEX,
                status=ProviderStatus.ERROR,
                message=str(e) or type(e).__name__,
                fetched_at=now,
            )

        pools = result.get("rateLimitsByLimitId") or {}
        limits = result.get("rateLimits") or pools.get("codex") or result
        main_id = limits.get("limitId") or "codex"
        metrics: list[QuotaMetric] = []
        main_blocked = False
        for key, pool in {main_id: limits, **pools}.items():
            if not isinstance(pool, dict):
                continue
            prefix = "" if key == main_id else f"{key}:"
            for slot in ("primary", "secondary"):
                window = pool.get(slot)
                if isinstance(window, dict):
                    metric = _metric_from_window(slot, window, prefix)
                    if metric:
                        metrics.append(metric)
                        if key == main_id and metric.remaining_percent == 0:
                            main_blocked = True

        plan = limits.get("planType")
        msg = f"ChatGPT/Codex plan: {plan}" if plan else "ChatGPT/Codex subscription limits"
        status = ProviderStatus.OK if metrics else ProviderStatus.DEGRADED
        if main_blocked:
            status = ProviderStatus.BLOCKED
        elif any(m.remaining_percent is not None and m.remaining_percent < 15 for m in metrics):
            status = ProviderStatus.DEGRADED
        return ProviderSnapshot(
            provider="openai",
            surface=QuotaSurface.CHATGPT_CODEX,
            status=status,
            message=msg,
            fetched_at=now,
            metrics=metrics,
        )
