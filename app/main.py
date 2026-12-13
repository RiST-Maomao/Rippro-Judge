from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import config
from .contest import get_contest
from .db import SessionLocal, engine
from .judge.worker import worker
from .migrate import run_migrations
from .routes import admin, api, auth, public

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    run_migrations(engine)
    with SessionLocal() as db:
        get_contest(db)
    if config.JUDGE_ENABLED:
        worker.start()
    yield
    worker.stop()


app = FastAPI(title="Rippro Judge", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie="rippro_session",
    max_age=7 * 24 * 3600,
    same_site="lax",
    https_only=config.SESSION_HTTPS_ONLY,
)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(public.router)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(api.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}
