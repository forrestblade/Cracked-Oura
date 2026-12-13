"""backend/src/llm.py reports its tool calls in the shape the frontend's SQL
preview reads (frontend/src/lib/thoughts.ts). The expected thoughts live in
frontend/tests/fixtures/analyst-thoughts.json, which the frontend test reads
too, so the two sides cannot drift apart unnoticed."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from backend.src import llm

FIXTURE = (Path(__file__).resolve().parents[1]
           / "frontend/tests/fixtures/analyst-thoughts.json")


def test_chat_thoughts_match_the_frontend_fixture(monkeypatch):
    expected = json.loads(FIXTURE.read_text())
    calls = [c for c in expected if c["type"] == "tool_call"]
    results = {c["params"]["query"]: r["content"]
               for c, r in zip(calls, [t for t in expected
                                       if t["type"] == "tool_result"])}
    replies = [
        {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": c["tool"],
             "input": {"query": c["params"]["query"]}}]}
        for i, c in enumerate(calls)
    ] + [{"stop_reason": "end_turn",
          "content": [{"type": "text", "text": "done"}]}]

    analyst = llm.DataAnalyst.__new__(llm.DataAnalyst)
    monkeypatch.setattr(analyst, "_call_claude",
                        lambda messages: replies.pop(0), raising=False)
    monkeypatch.setattr(analyst, "_run_sql", results.__getitem__,
                        raising=False)

    out = analyst.chat([{"role": "user", "content": "how did I sleep?"}])

    assert out == {"response": "done", "thoughts": expected}
    assert llm.SQL_TOOL["name"] == "sql_query"


def test_refused_and_failed_queries_are_not_ok(tmp_path):
    """The fixture's refused result is what _run_sql really answers, and a
    query SQLite rejects is marked not ok too, so the preview can tell."""
    expected = json.loads(FIXTURE.read_text())
    refused = next(t for t in expected if t.get("ok") is False)
    analyst = llm.DataAnalyst.__new__(llm.DataAnalyst)
    analyst.db_path = str(tmp_path / "empty.db")

    sqlite3.connect(analyst.db_path).close()

    assert analyst._run_sql("DELETE FROM sleep") == refused["content"]
    assert llm._sql_ok(refused["content"]) is False
    assert llm._sql_ok(analyst._run_sql("SELECT * FROM no_such_table")) is False
    assert llm._sql_ok(analyst._run_sql("SELECT 1 AS one")) is True
