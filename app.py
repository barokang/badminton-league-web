"""FastAPI app for the badminton league web app (single fixed league, no auth).

Run locally:  uvicorn app:app --reload --port 8000
On Render:    uvicorn app:app --host 0.0.0.0 --port $PORT
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from keepalive import DEFAULT_INTERVAL_S, KEEP_ALIVE_WINDOW_S, KeepAlive
from store import KST, ApiError, Store

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = str(BASE_DIR / "data" / "league.db")


class StartIn(BaseModel):
    mode: str = "doubles"
    playerCount: int = Field(default=6, ge=4, le=12)
    matchCount: int = Field(default=15, ge=1, le=100)
    targetPoints: int = 11
    names: list[str] = Field(default_factory=list)
    regenerate: bool = False


class ScoreIn(BaseModel):
    s1: int | None = None
    s2: int | None = None


class RestoreIn(BaseModel):
    settings: StartIn
    matches: list[dict] = Field(default_factory=list)
    scores: dict[str, dict] = Field(default_factory=dict)


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, KST).isoformat(timespec="seconds")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:  # pragma: no cover - bad env value keeps the default
        return default


def create_app(
    db_path: str | None = None,
    *,
    keep_alive: bool | None = None,
    keep_alive_interval: float | None = None,
    keep_alive_window: float | None = None,
    keep_alive_url: str | None = None,
    keep_alive_ping=None,
) -> FastAPI:
    store = Store(db_path or os.environ.get("DB_PATH", DEFAULT_DB_PATH))
    interval = _env_float("KEEP_ALIVE_INTERVAL_S", DEFAULT_INTERVAL_S) if keep_alive_interval is None else keep_alive_interval
    window = _env_float("KEEP_ALIVE_WINDOW_S", KEEP_ALIVE_WINDOW_S) if keep_alive_window is None else keep_alive_window
    enabled = keep_alive
    if enabled is None:
        enabled = os.environ.get("KEEP_ALIVE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
    supervisor = KeepAlive(
        store,
        base_url=keep_alive_url,
        interval=interval,
        window=window,
        ping=keep_alive_ping,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(supervisor.run_forever()) if enabled else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="배드민턴 리그전",
        version="1.0.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.keep_alive = supervisor

    @app.exception_handler(ApiError)
    async def _api_error_handler(_request: Request, exc: ApiError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.middleware("http")
    async def _no_store_for_html(request: Request, call_next):
        response = await call_next(request)
        ctype = response.headers.get("content-type", "")
        if ctype.startswith("text/html"):
            response.headers["Cache-Control"] = "no-store, must-revalidate"
        return response

    @app.get("/api/state")
    def get_state():
        return store.get_state()

    @app.get("/api/health")
    def health():
        info = store.health()
        info["dbPath"] = store.path
        # Not shown on the board: the screen stays clean, but the state is
        # visible here for checking that the free instance is being held awake.
        info["keepAlive"] = {
            "active": store.keep_alive_active(window=supervisor.window),
            "windowSeconds": supervisor.window,
            "intervalSeconds": supervisor.interval,
            "lastModifiedAt": _iso(store.last_modified_ts()),
            "keepAliveUntil": _iso(store.keep_alive_until(window=supervisor.window)),
            # process-local counters: proof that this instance is pinging itself
            "pingsSent": supervisor.pings_sent,
            "lastPingAt": _iso(supervisor.last_ping_at),
        }
        return info

    @app.post("/api/start")
    def start(payload: StartIn):
        return store.start_league(
            mode=payload.mode,
            player_count=payload.playerCount,
            match_count=payload.matchCount,
            target_points=payload.targetPoints,
            names=payload.names,
            regenerate=payload.regenerate,
        )

    @app.put("/api/matches/{idx}/score")
    def put_score(idx: int, payload: ScoreIn):
        fields = payload.model_fields_set
        return store.set_score(
            idx,
            payload.s1,
            payload.s2,
            has_s1="s1" in fields,
            has_s2="s2" in fields,
        )

    @app.post("/api/scores/reset")
    def reset_scores():
        return store.reset_scores()

    @app.post("/api/restore")
    def restore(payload: RestoreIn):
        s = payload.settings
        return store.restore(
            mode=s.mode,
            player_count=s.playerCount,
            match_count=s.matchCount,
            target_points=s.targetPoints,
            names=s.names,
            matches=payload.matches,
            scores=payload.scores,
        )

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    app.mount("/", StaticFiles(directory=str(BASE_DIR / "static"), html=True), name="static")
    return app


app = create_app()
