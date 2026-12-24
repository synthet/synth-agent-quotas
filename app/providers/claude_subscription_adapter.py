import asyncio
import json
import re
import time
from datetime import datetime, timezone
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

_SESSION_RE = re.compile(
    r"Current session:\s*(\d+(?:\.\d+)?)\s*%\s*used(?:\s*·\s*resets\s+(.+?))?(?:\n|$)",
    re.IGNORECASE,
)
_WEEK_RE = re.compile(
    r"Current week\s*\(([^)]+)\):\s*(\d+(?:\.\d+)?)\s*%\s*used"
    r"(?:\s*·\s*day\s+\d+\s+of\s+\d+)?(?:\s*·\s*resets\s+(.+?))?(?:\n|$)",
    re.IGNORECASE,
)

_GENERAL_LIMITS = {"session", "five_hour", "week_all_models", "seven_day"}

BRIDGE_FILES = (
    ".cc-statusbar-quota.json",
    "usage-exact.json",
    "rate-limits.json",
)


def _metric_from_used_percent(
    name: str,
    used_pct: float,
    window: MetricWindow,
    resets_at: str | None,
    source: MetricSource,
    window_label: str | None = None,
) -> QuotaMetric:
    return QuotaMetric(
        name=name,
        surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
        window=window,
        window_label=window_label,
        used_percent=used_pct,
        remaining_percent=max(0.0, 100.0 - used_pct),
        unit="percent",
        resets_at=resets_at,
        source=source,
    )


def _parse_usage_text(text: str) -> list[QuotaMetric]:
    metrics: list[QuotaMetric] = []
    session = _SESSION_RE.search(text)
    if session:
        session_reset = (session.group(2) or "").strip() or None
        metrics.append(
            _metric_from_used_percent(
                "session",
                float(session.group(1)),
                MetricWindow.FIVE_H,
                session_reset,
                MetricSource.OFFICIAL_LOCAL_CLI,
                "5-hour session",
            )
        )
    for match in _WEEK_RE.finditer(text):
        label = match.group(1).strip().lower().replace(" ", "_")
        used = float(match.group(2))
        reset_hint = (match.group(3) or "").strip() or None
        metrics.append(
            _metric_from_used_percent(
                f"week_{label}",
                used,
                MetricWindow.WEEKLY,
                reset_hint,
                MetricSource.OFFICIAL_LOCAL_CLI,
                f"Weekly ({label})",
            )
        )
    return metrics


def _oauth_access_token_present(claude_dir: Path) -> bool:
    path = claude_dir / ".credentials.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    oauth = data.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return False
    token = oauth.get("accessToken") or oauth.get("access_token")
    return isinstance(token, str) and bool(token.strip())


def _empty_usage_message(claude_dir: Path) -> str:
    if not _oauth_access_token_present(claude_dir):
        return "Claude Code is not signed in. Open Claude Code and sign in, then refresh."
    return "`claude -p /usage` returned no plan limits"


def _parse_bridge_file(path: Path) -> list[QuotaMetric]:
    try:
        if time.time() - path.stat().st_mtime > 300:
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []

    metrics: list[QuotaMetric] = []
    limits = data.get("rate_limits") or data
    if isinstance(limits, dict):
        mapping = (
            ("five_hour", "five_hour", MetricWindow.FIVE_H, "5-hour session"),
            ("seven_day", "seven_day", MetricWindow.WEEKLY, "Weekly pool"),
        )
        for key, name, window, label in mapping:
            block = limits.get(key)
            if not isinstance(block, dict):
                continue
            used = block.get("used_percentage")
            if used is None:
                used = block.get("utilization")
            resets = block.get("resets_at")
            resets_at = None
            try:
                used = float(used)
                if not 0 <= used <= 100:
                    continue
                if resets is not None:
                    if isinstance(resets, str) and not resets.isdigit():
                        reset = datetime.fromisoformat(resets)
                    else:
                        reset = datetime.fromtimestamp(int(resets), tz=timezone.utc)
                    if reset.timestamp() <= time.time():
                        continue
                    resets_at = reset.isoformat()
            except (ValueError, TypeError, OverflowError, OSError):
                continue
            metrics.append(
                _metric_from_used_percent(
                    name,
                    used,
                    window,
                    resets_at,
                    MetricSource.OFFICIAL_LOCAL_CLI,
                    label,
                )
            )
    return metrics


def merge_limits(fresh: list[QuotaMetric], older: list[QuotaMetric]) -> list[QuotaMetric]:
    """Add the older limits that are missing from the fresh ones.

    The cache and `/usage` name the general limits differently, so those match by window.
    """
    windows = {m.window for m in fresh if m.name in _GENERAL_LIMITS}
    return fresh + [m for m in older if m.name not in _GENERAL_LIMITS or m.window not in windows]


def _evaluate_status(metrics: list[QuotaMetric]) -> ProviderStatus:
    if not metrics:
        return ProviderStatus.DEGRADED
    if any(m.remaining_percent is not None and m.remaining_percent <= 0 for m in metrics):
        return ProviderStatus.BLOCKED
    if any(m.remaining_percent is not None and m.remaining_percent < 15 for m in metrics):
        return ProviderStatus.DEGRADED
    return ProviderStatus.OK


async def _run_claude_usage(claude_exe: str, timeout_sec: float) -> tuple[str | None, str]:
    # The Docker proxy only accepts the original four arguments.
    options = [] if Path(claude_exe).resolve().name == "host_cli.py" else [
        "--no-session-persistence", "--strict-mcp-config",
    ]
    proc = await asyncio.create_subprocess_exec(
        claude_exe,
        "-p",
        "/usage",
        *options,
        "--output-format",
        "json",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **subprocess_kwargs(),
    )
    try:
        stdout, stderr = await communicate(proc, timeout_sec)
    except asyncio.TimeoutError:
        return None, "timed out"
    err = (stderr or b"").decode("utf-8", errors="replace").strip()[:300]
    if proc.returncode != 0 or not stdout:
        return None, err or f"exit {proc.returncode}"
    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None, err or "invalid JSON"
    if not isinstance(payload, dict):
        return None, err or "unexpected payload"
    result = payload.get("result")
    if not isinstance(result, str) or not result.strip():
        return None, err or "empty result"
    return result, ""


class ClaudeSubscriptionAdapter(ProviderAdapter):
    provider_id = "anthropic.claude_subscription"

    async def fetch(self, client: httpx.AsyncClient, settings: Settings) -> ProviderSnapshot:
        now = datetime.utcnow()
        claude_dir = Path.home() / ".claude"

        cached = None
        for name in BRIDGE_FILES:
            metrics = _parse_bridge_file(claude_dir / name)
            if metrics:
                cached = ProviderSnapshot(
                    provider="anthropic",
                    surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
                    status=_evaluate_status(metrics),
                    message=f"Claude subscription (cached {name})",
                    fetched_at=datetime.utcfromtimestamp((claude_dir / name).stat().st_mtime),
                    metrics=metrics,
                )
                if len(metrics) == 2:
                    return cached

        if cached:
            # Used only when `/usage` cannot supply the limits this cache lacks.
            cached.incomplete = True
            cached.message = "Some Claude limits could not be read."
            if cached.status == ProviderStatus.OK:
                cached.status = ProviderStatus.PARTIAL

        claude_exe = settings.claude_command or resolve_cli("claude")
        if not claude_exe:
            return cached or ProviderSnapshot(
                provider="anthropic",
                surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
                status=ProviderStatus.SKIPPED,
                message="Install Claude Code CLI (`claude`) and sign in",
                fetched_at=now,
            )

        text, err = await _run_claude_usage(claude_exe, settings.claude_usage_timeout_sec)
        if not text:
            hint = f" ({err})" if err else ""
            return cached or ProviderSnapshot(
                provider="anthropic",
                surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
                status=ProviderStatus.ERROR,
                message=f"`claude -p /usage` failed or timed out{hint}",
                fetched_at=now,
            )

        metrics = _parse_usage_text(text)
        if cached and not metrics:
            return cached
        if cached:
            metrics = merge_limits(metrics, cached.metrics)
        if not metrics:
            return ProviderSnapshot(
                provider="anthropic",
                surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
                status=ProviderStatus.DEGRADED,
                message=_empty_usage_message(claude_dir),
                fetched_at=now,
            )
        return ProviderSnapshot(
            provider="anthropic",
            surface=QuotaSurface.CLAUDE_SUBSCRIPTION,
            status=_evaluate_status(metrics),
            message="Claude Code subscription (`/usage`, no API tokens)",
            fetched_at=now,
            metrics=metrics,
        )
