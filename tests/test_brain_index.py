"""Metadata-only indexed-note inventory, without model or filesystem calls."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, Mock

import pytest

import server


def row(file, title=None, description=None, indexed=None, category="Books", node_type="note"):
    return dict(file=file, note_title=title, description=description, indexed_at=indexed,
                category=category, node_type=node_type)


@pytest.fixture
def database(monkeypatch):
    conn = MagicMock()
    cursor = conn.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = []
    connect = Mock(return_value=conn)
    monkeypatch.setattr(server, "connect", connect)
    monkeypatch.setattr(server, "embed", Mock(side_effect=AssertionError("embedding is forbidden")))
    return conn, cursor, connect


def test_index_empty_does_not_embed(database):
    conn, cursor, connect = database
    assert server.brain_index() == {"notes": [], "next_cursor": None}
    connect.assert_called_once_with()
    conn.__exit__.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert params == ("", 51)
    assert "FROM files" in sql and "LEFT JOIN" in sql
    assert "embedding" not in sql.lower()
    assert "DISTINCT ON" in sql


def test_index_note_metadata_fallback_and_excerpt(database):
    _, cursor, _ = database
    cursor.fetchall.return_value = [
        row("Books/first.md", "Actual note title", "First line\n  second line " + "x"*300),
        row("Ideas/no-title.md", None, None, category=None, node_type=None),
    ]
    result = server.brain_index()
    a, b = result["notes"]
    assert a["title"] == "Actual note title"
    assert a["description"].startswith("First line second line ")
    assert len(a["description"]) <= 160
    assert "\n" not in a["description"]
    assert a["category"] == "Books" and a["node_type"] == "note"
    assert b == dict(file="Ideas/no-title.md", title="no-title", description="",
                     category=None, node_type=None, indexed=None, recency="unknown")
    assert result["next_cursor"] is None


def test_index_paginated_uses_file_cursor_not_offset(database):
    _, cursor, _ = database
    cursor.fetchall.side_effect = [
        [row("a.md"), row("b.md"), row("c.md")],
        [row("c.md")],
    ]
    first = server.brain_index(limit=2)
    assert [n["file"] for n in first["notes"]] == ["a.md", "b.md"]
    assert first["next_cursor"] == "b.md"
    second = server.brain_index(limit=2, after=first["next_cursor"])
    assert [n["file"] for n in second["notes"]] == ["c.md"]
    assert second["next_cursor"] is None
    assert cursor.execute.call_args.args[1] == ("b.md", 3)
    assert "OFFSET" not in cursor.execute.call_args.args[0].upper()


def test_index_parameterizes_opaque_file_cursor(database):
    _, cursor, _ = database
    after = "Czech/žluťoučký' OR TRUE --.md"
    server.brain_index(limit=100, after=after)
    sql, params = cursor.execute.call_args.args
    assert after not in sql
    assert params == (after, 101)


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5])
def test_index_invalid_limit_does_not_connect(database, limit):
    _, _, connect = database
    with pytest.raises(ValueError):
        server.brain_index(limit=limit)
    connect.assert_not_called()


@pytest.mark.parametrize("after", [None, 42, "a\0b"])
def test_index_invalid_cursor_does_not_connect(database, after):
    _, _, connect = database
    with pytest.raises(ValueError):
        server.brain_index(after=after)
    connect.assert_not_called()


def test_index_database_failure_closes_connection(database):
    conn, cursor, _ = database
    cursor.execute.side_effect = RuntimeError("fixture database unavailable")
    with pytest.raises(RuntimeError):
        server.brain_index()
    conn.__exit__.assert_called_once()


@pytest.mark.parametrize("date,expected", [
    ("2026-12-08", "hot"), ("2026-12-01", "hot"),
    ("2026-11-30", "warm"), ("2026-11-08", "warm"),
    ("2026-11-07", "cold"), ("2026-12-09", "unknown"), (None, "unknown"),
])
def test_index_recency_uses_index_date_not_guessed_edit_date(date, expected):
    value = datetime.fromisoformat(date).replace(tzinfo=timezone.utc) if date else None
    actual_date, bucket = server._index_recency(value, datetime(2026, 12, 8).date())
    assert actual_date == date
    assert bucket == expected


def test_index_recency_normalizes_to_utc():
    value = datetime.fromisoformat("2026-12-09T00:30:00+02:00")
    assert server._index_recency(value, datetime(2026, 12, 8).date()) == ("2026-12-08", "hot")


def test_index_tool_registered():
    import asyncio
    tools = asyncio.run(server.mcp.list_tools())
    assert any(tool.name == "brain_index" for tool in tools)
