"""backend/src/api/main.py setup_logging and backend/src/api/claude.py's
answer to a bad OAuth code."""
from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException

from backend.src import claude_auth
from backend.src.api import claude, main
from backend.src.paths import DATA_DIR_ENV


@pytest.fixture
def root_logger():
    """The root logger without the app's own handlers, put back after."""
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    root.handlers = [h for h in root.handlers
                     if type(h) not in (logging.StreamHandler,
                                        logging.FileHandler)]
    root.setLevel(logging.WARNING)
    yield root
    for h in root.handlers:
        if h not in saved[0]:
            h.close()
    root.handlers, _ = saved
    root.setLevel(saved[1])


def test_setup_logging_twice_adds_each_handler_once(root_logger, tmp_path,
                                                    monkeypatch):
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))
    log_file = main.setup_logging()
    assert main.setup_logging() == log_file
    kinds = [type(h) for h in root_logger.handlers]
    assert kinds.count(logging.FileHandler) == 1
    assert kinds.count(logging.StreamHandler) == 1
    # INFO is written: the root level was WARNING before
    assert root_logger.level == logging.INFO
    for h in root_logger.handlers:
        h.flush()
    assert "API Starting... Logging to" in (tmp_path / "backend_debug.log"
                                             ).read_text()


def test_bad_oauth_code_is_400(monkeypatch):
    def finish(code):
        raise ValueError("invalid_grant")

    monkeypatch.setattr(claude_auth, "finish_auth", finish)
    with pytest.raises(HTTPException) as e:
        claude.auth_finish(claude.FinishRequest(code="nope"))
    assert e.value.status_code == 400 and e.value.detail == "invalid_grant"
