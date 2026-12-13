import os
import logging
import traceback

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .models import Base
from .paths import get_user_data_dir, user_data_dir

# Configure Logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Database")

# --- Configuration ---

# Path only: nothing is created at import time. init_db() creates the folder.
BASE_DIR = user_data_dir()
DB_PATH = os.path.join(BASE_DIR, "oura_database.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"

# --- SQLAlchemy Setup ---


def _make_engine(url: str):
    # echo=False disables raw SQL logging to keep console output clean.
    # check_same_thread=False is required because FastAPI serves sync
    # endpoints from a threadpool, so pooled SQLite connections cross
    # thread boundaries.
    return create_engine(url, echo=False,
                         connect_args={"check_same_thread": False})


engine = _make_engine(DATABASE_URL)

# Session factory for creating new database sessions
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# --- Utilities ---


def _use_data_dir(base) -> None:
    """Point the database at `base`. Rebinds SessionLocal in place, so code
    that imported it before init_db() picks up the new location."""
    global BASE_DIR, DB_PATH, DATABASE_URL, engine
    old = engine
    BASE_DIR = base
    DB_PATH = os.path.join(base, "oura_database.db")
    DATABASE_URL = f"sqlite:///{DB_PATH}"
    engine = _make_engine(DATABASE_URL)
    SessionLocal.configure(bind=engine)
    old.dispose()


def init_db():
    """
    Initializes the database schema.
    Creates all tables defined in `models.py` if they do not already exist.
    """
    try:
        # Create the data folder and verify we can write to it. If it could
        # not be made, get_user_data_dir() returns its fallback folder, and
        # the database has to move there with it.
        data_dir = get_user_data_dir()
        if os.path.abspath(data_dir) != os.path.abspath(BASE_DIR):
            logger.warning(f"Database moves to the fallback folder {data_dir}")
            _use_data_dir(data_dir)
        test_file = os.path.join(BASE_DIR, "write_test.tmp")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write("test")
        os.remove(test_file)
    except Exception as e:
        # CRITICAL: Write crash report to Documents
        crash_file = os.path.expanduser("~/Documents/cracked_oura_backend_crash.txt")
        with open(crash_file, "w", encoding="utf-8") as f:
            f.write(f"Database Config CRASH: {e}\n")
            f.write(traceback.format_exc())
        raise

    try:
        Base.metadata.create_all(bind=engine)
        logger.info(f"Database initialized at {DB_PATH}")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        raise e


def get_db():
    """
    FastAPI Dependency for database sessions.
    Ensures that a session is created for each request and closed afterwards.

    Yields:
        Session: The SQLAlchemy database session.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
