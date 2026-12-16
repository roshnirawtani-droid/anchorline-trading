"""Anchorline Capital AI trading pilot: one FastAPI app serving the dashboards and running the scheduler."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import config
from app.auth import NotLoggedIn
from app.db import init_db, session_scope
from app.seed import seed
from app.web import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with session_scope() as db:
        seed(db)
    sched = None
    if config.settings.scheduler_enabled and not config.settings.serverless:
        from app.scheduler import start_scheduler

        sched = start_scheduler()
    yield
    if sched:
        sched.shutdown(wait=False)


def create_app() -> FastAPI:
    app = FastAPI(title="Anchorline AI Trading Pilot", lifespan=lifespan)
    https = config.settings.public_base_url.startswith("https")
    app.add_middleware(SessionMiddleware, secret_key=config.settings.app_secret_key, same_site="lax",
                       https_only=https, max_age=60 * 60 * 12)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(router)

    @app.exception_handler(NotLoggedIn)
    async def _not_logged_in(request: Request, exc: NotLoggedIn):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Not logged in"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    return app


app = create_app()
