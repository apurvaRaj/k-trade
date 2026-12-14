"""The dashboard web app: GET only, read-only database connection (ADR-0024)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Engine

from algot.clock import IST, WallClock
from algot.dashboard import queries, render


def create_app(
    db: Engine,
    venture_stop: Decimal,
    disk_paths: tuple[str, ...] = ("/",),
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    now = clock or WallClock().now
    app = FastAPI(title="AlgoT dashboard", docs_url=None, redoc_url=None, openapi_url=None)

    def _day(value: str | None) -> date:
        if value is None:
            return now().astimezone(IST).date()
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=422, detail="day must be YYYY-MM-DD") from None

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def index(day: str | None = None) -> str:
        d, t = _day(day), now()
        return render.page(d, t, queries.snapshot(db, d, t, venture_stop, disk_paths))

    @app.get("/api/snapshot")
    def api_snapshot(day: str | None = None) -> JSONResponse:
        d, t = _day(day), now()
        data = queries.snapshot(db, d, t, venture_stop, disk_paths)
        return JSONResponse(content=_jsonable(data))

    return app


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)
