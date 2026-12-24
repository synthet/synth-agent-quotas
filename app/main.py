import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import get_settings
from app.models.quota import DashboardSnapshot
from app.providers import split_reachable
from app.services.aggregator import PROBE_SURFACES, refresh_snapshot
from app.state import AppState

ROOT = Path(__file__).resolve().parent.parent
jinja_env = Environment(
    loader=FileSystemLoader(str(ROOT / "templates")),
    autoescape=select_autoescape(["html", "xml"]),
)


def _fmt_metric(val):
    if val is None:
        return "—"
    if isinstance(val, float):
        if val == int(val) and abs(val) < 1e6:
            return str(int(val))
        return f"{val:.1f}" if abs(val) >= 10 else f"{val:.2f}"
    return val


def _fmt_reset(val: str) -> str:
    """Show ISO reset times as 'Nov 12, 18:53 UTC'; leave other text (e.g. Claude's) as is."""
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return val
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return f"{dt:%b} {dt.day}, {dt:%H:%M} UTC"


jinja_env.filters["fmt"] = _fmt_metric
jinja_env.filters["reset"] = _fmt_reset
app_state = AppState()

APP_VERSION = "0.1.0"


async def _run_refresh(probe: str | None = None) -> None:
    if app_state.refresh_lock.locked():
        if probe:
            raise HTTPException(409, "Refresh in progress")
        return
    async with app_state.refresh_lock:
        app_state.refreshing = True
        try:
            settings = get_settings()
            app_state.interval = max(30, settings.probe_interval_sec)
            app_state.snapshot = await refresh_snapshot(settings, app_state.snapshot, probe=probe)
            if not probe:
                app_state.last_refresh = datetime.utcnow()
        finally:
            app_state.refreshing = False


async def _poll_loop() -> None:
    while True:
        app_state.refresh_requested.clear()
        try:
            await _run_refresh()
        except Exception as exc:
            logging.error("Refresh failed (%s)", type(exc).__name__)
            await asyncio.sleep(30)
        await app_state.refresh_requested.wait()


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_poll_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="AI Quotas Dashboard", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(ROOT / "assets" / "ai-quotas.ico", media_type="image/x-icon")


def _snapshot_or_empty() -> DashboardSnapshot:
    if not app_state.refreshing and (
        not app_state.last_refresh
        or (datetime.utcnow() - app_state.last_refresh).total_seconds() >= app_state.interval
    ):
        app_state.refresh_requested.set()
    if app_state.snapshot:
        return app_state.snapshot
    return DashboardSnapshot(fetched_at=datetime.utcnow(), providers=[])


def _template_context(request: Request) -> dict:
    settings = get_settings()
    snapshot = _snapshot_or_empty()
    shown, hidden = split_reachable(snapshot.providers, settings.hide_unreachable)
    next_check = 2
    if app_state.last_refresh:
        elapsed = (datetime.utcnow() - app_state.last_refresh).total_seconds()
        next_check = max(1, app_state.interval - int(elapsed))
    return {
        "request": request,
        "snapshot": snapshot.model_copy(update={"providers": shown}),
        "hidden_providers": hidden,
        "last_refresh": app_state.last_refresh,
        "refreshing": app_state.refreshing or app_state.refresh_requested.is_set(),
        "probe_interval_sec": max(30, settings.probe_interval_sec),
        "next_check": next_check,
        "probe_surfaces": PROBE_SURFACES if settings.probe_enabled else set(),
        "quota_scope": settings.quota_scope,
    }


def _render(template_name: str, request: Request) -> HTMLResponse:
    html = jinja_env.get_template(template_name).render(_template_context(request))
    return HTMLResponse(html)


@app.get("/")
async def dashboard(request: Request):
    return _render("dashboard.html", request)


@app.get("/fragments/providers")
async def providers_fragment(request: Request):
    return _render("partials/providers.html", request)


@app.get("/api/health")
async def health():
    settings = get_settings()
    return {
        "version": APP_VERSION,
        "quota_scope": settings.quota_scope,
        "last_refresh": app_state.last_refresh.isoformat() + "Z" if app_state.last_refresh else None,
        "refreshing": app_state.refreshing,
    }


@app.get("/api/snapshot")
async def api_snapshot():
    snap = _snapshot_or_empty()
    return JSONResponse(content=snap.model_dump(mode="json"))


@app.post("/api/refresh")
async def api_refresh(request: Request):
    probe = request.headers.get("X-Quota-Probe")
    if probe is not None and probe not in PROBE_SURFACES:
        raise HTTPException(400, "Unknown API probe")
    await _run_refresh(probe)
    snap = _snapshot_or_empty()
    return JSONResponse(content=snap.model_dump(mode="json"))
