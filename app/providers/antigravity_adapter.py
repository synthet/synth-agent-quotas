import asyncio
import json
from datetime import datetime
from pathlib import Path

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


def _window_from_id(window: str) -> MetricWindow:
    w = (window or "").lower()
    if w == "5h" or "5" in w and "hour" in w:
        return MetricWindow.FIVE_H
    if w == "weekly" or "week" in w:
        return MetricWindow.WEEKLY
    return MetricWindow.UNKNOWN


class AntigravityAdapter(ProviderAdapter):
    provider_id = "google.antigravity"

    async def fetch(self, client: httpx.AsyncClient, settings: Settings) -> ProviderSnapshot:
        now = datetime.utcnow()
        exe = settings.antigravity_command or resolve_cli("agy")
        if not exe:
            return ProviderSnapshot(
                provider="google",
                surface=QuotaSurface.ANTIGRAVITY,
                status=ProviderStatus.SKIPPED,
                message="Antigravity CLI (agy) not found on PATH",
                fetched_at=now,
            )

        try:
            commands = [("-p", "/usage", "--output-format", "json")]
            if Path(exe).resolve().name != "host_cli.py":
                commands.insert(0, ("usage", "--json"))
            for args in commands:
                proc = await asyncio.create_subprocess_exec(
                    exe, *args,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **subprocess_kwargs(),
                )
                stdout, stderr = await communicate(proc, 45)
                if proc.returncode == 0 or b"unknown command" not in stderr.lower():
                    break
        except TimeoutError:
            return ProviderSnapshot(
                provider="google",
                surface=QuotaSurface.ANTIGRAVITY,
                status=ProviderStatus.ERROR,
                message="agy /usage timed out",
                fetched_at=now,
            )

        if proc.returncode != 0:
            return ProviderSnapshot(
                provider="google",
                surface=QuotaSurface.ANTIGRAVITY,
                status=ProviderStatus.ERROR,
                message="Antigravity could not read usage. Check agy sign-in.",
                fetched_at=now,
            )

        try:
            payload = json.loads(stdout)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return ProviderSnapshot(
                provider="google",
                surface=QuotaSurface.ANTIGRAVITY,
                status=ProviderStatus.ERROR,
                message="Invalid JSON from agy /usage",
                fetched_at=now,
            )

        cmd = payload.get("command") or {}
        data = cmd.get("data") or {}
        groups = data.get("groups") or []
        metrics: list[QuotaMetric] = []

        for group in groups:
            if not isinstance(group, dict):
                continue
            group_name = str(group.get("name") or "group")
            for bucket in group.get("buckets") or []:
                if not isinstance(bucket, dict):
                    continue
                frac = bucket.get("remaining_fraction")
                if frac is None:
                    continue
                try:
                    remaining_pct = float(frac) * 100.0
                except (TypeError, ValueError):
                    continue
                if not 0 <= remaining_pct <= 100:
                    continue
                used_pct = max(0.0, 100.0 - remaining_pct)
                bid = bucket.get("id") or bucket.get("name") or "bucket"
                metrics.append(
                    QuotaMetric(
                        name=f"{group_name}:{bid}",
                        surface=QuotaSurface.ANTIGRAVITY,
                        window=_window_from_id(str(bucket.get("window") or "")),
                        window_label=bucket.get("name") or group_name,
                        used_percent=used_pct,
                        remaining_percent=remaining_pct,
                        unit="percent",
                        resets_at=bucket.get("reset_time"),
                        source=MetricSource.OFFICIAL_LOCAL_CLI,
                    )
                )

        status = ProviderStatus.OK if metrics else ProviderStatus.DEGRADED
        if any(m.remaining_percent is not None and m.remaining_percent <= 0 for m in metrics):
            main_blocked = any(
                m.remaining_percent is not None
                and m.remaining_percent <= 0
                and "gemini models" in m.name.lower()
                for m in metrics
            )
            status = ProviderStatus.BLOCKED if main_blocked else ProviderStatus.DEGRADED
        elif any(m.remaining_percent is not None and m.remaining_percent < 15 for m in metrics):
            status = ProviderStatus.DEGRADED

        return ProviderSnapshot(
            provider="google",
            surface=QuotaSurface.ANTIGRAVITY,
            status=status,
            message="Antigravity subscription (agy usage)",
            fetched_at=now,
            metrics=metrics,
        )
