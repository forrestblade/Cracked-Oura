import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.src.api.routes import router
from backend.src.api.ring import ring_router
from backend.src.api.claude import claude_router
from backend.src.claude_auth import secure_token_file
from backend.src.config import config_manager
from backend.src.database import init_db
from backend.src.paths import get_user_data_dir

logger = logging.getLogger("API")
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging() -> str:
    """Creates the data folder and sends root logging to backend_debug.log
    there as well as the console. Runs at app start, not at import, so that
    importing the backend (tests, scripts, PyInstaller analysis) creates no
    files. Safe to call more than once."""
    log_file = os.path.join(get_user_data_dir(), "backend_debug.log")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(
        isinstance(h, logging.FileHandler)
        and os.path.abspath(h.baseFilename) == os.path.abspath(log_file)
        for h in root.handlers
    ):
        handler = logging.FileHandler(log_file)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(stream)
    logger.info(f"API Starting... Logging to {log_file}")
    return log_file


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    secure_token_file()
    config_manager.ensure()
    init_db()
    yield


app = FastAPI(
    title="Cracked Oura API",
    description="API for accessing Oura Ring data stored in local SQLite database.",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS: only the app's own pages may read the API. Binding to 127.0.0.1 does
# not keep other websites out: any page open in the browser can fetch
# localhost, and with a wildcard origin it could read the health data. So:
# the Vite dev server (what Electron loads in dev) and the backend serving
# frontend/dist itself. The packaged app loads dist/index.html from file://;
# Electron sends no Origin from there and applies no CORS check, so it needs
# no entry (checked with Electron 39). CRACKED_OURA_CORS_ORIGINS adds more,
# comma-separated.
APP_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]


def allowed_origins() -> list[str]:
    extra = os.environ.get("CRACKED_OURA_CORS_ORIGINS", "")
    return APP_ORIGINS + [o.strip() for o in extra.split(",") if o.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(router)
app.include_router(ring_router)
app.include_router(claude_router)

# Mount Static Files
# Robustly find the frontend/dist directory relative to this file
# backend/src/api/main.py -> ../../../frontend/dist
current_dir = os.path.dirname(os.path.abspath(__file__))
dist_dir = os.path.join(current_dir, "../../../frontend/dist")

if os.path.exists(dist_dir):
    app.mount("/", StaticFiles(directory=dist_dir, html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    import sys

    # Check if running as a PyInstaller bundle
    if getattr(sys, "frozen", False):
        try:
            # Production (Frozen)
            uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)
        except Exception as e:
            # Emergency logging if startup fails
            import traceback

            try:
                log_path = os.path.join(get_user_data_dir(), "startup_crash.log")
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write(f"Startup Crash: {e}\n")
                    f.write(traceback.format_exc())
            except Exception:
                pass  # Failed to write log
            raise e
    else:
        # Development. NO --reload: on Windows the reloader wedges and
        # orphans workers that keep serving stale code on :8000
        # (see docs/notes/SESSION-HANDOFF-2026-07-21.md, gotcha #1).
        uvicorn.run(
            "backend.src.api.main:app", host="127.0.0.1", port=8000, reload=False
        )
