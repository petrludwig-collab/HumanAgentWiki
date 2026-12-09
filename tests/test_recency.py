"""Deterministic opt-in time-sensitive RRF tests; no database or model."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock

import pytest

import cli
import server
import web


NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def hit(i, kind="point-in-time", age=0, *, updated=None):
    if updated is None and age is not None:
        updated = NOW - timedelta(days=age)
    return dict(id=i, file=f"{i}.md", category="Notes", node_type=kind,
                title=f"Note {i}", links=[], text="Synthetic note", updated_at=updated)


@pytest.fixture
def retrieval(monkeypatch):
    conn = MagicMock()
    cursor = conn.cursor.return_value
    connect = Mock(return_value=conn)
    embed = Mock(return_value=[[0.1]])
    monkeypatch.setattr(server, "connect", connect)
    monkeypatch.setattr(server, "embed", embed)
    return conn, cursor, connect, embed


def search_with(retrieval, vector, text, **kwargs):
    _, cursor, _, _ = retrieval
    cursor.fetchall.side_effect = [vector, text]
    return [h["id"] for h in server.search("fixture", **kwargs)]


def test_recency_default_preserves_original_rrf(retrieval):
    old, fresh, other = hit(1, age=100), hit(2), hit(3, "evergreen", age=999)
    assert search_with(retrieval, [old, fresh, other], [old, other, fresh]) == [1, 2, 3]


def test_recency_explicit_zero_preserves_original_rrf(retrieval):
    old, fresh = hit(1, age=100), hit(2)
    assert search_with(retrieval, [old, fresh], [old, fresh],
                       recency_half_life_days=0) == [1, 2]


def test_recency_reorders_close_time_sensitive_results_before_top_k(retrieval, monkeypatch):
    clock = Mock(return_value=NOW)
    monkeypatch.setattr(server, "_recency_now", clock)
    old, fresh = hit(1, age=120), hit(2)
    assert search_with(retrieval, [old, fresh], [old, fresh], k=1,
                       recency_half_life_days=30) == [2]
    clock.assert_called_once_with()


@pytest.mark.parametrize("kind", ["evergreen", "runnable", "note", "hub", "custom", None])
def test_recency_non_time_sensitive_types_are_neutral(kind):
    assert server._recency_weight(hit(1, kind, age=1000), 30, NOW) == 1.0


@pytest.mark.parametrize("age, expected", [(0, 1.0), (30, .875), (60, .8125), (30000, .75)])
def test_recency_gentle_bounded_curve(age, expected):
    assert server._recency_weight(hit(1, age=age), 30, NOW) == pytest.approx(expected)


@pytest.mark.parametrize("updated", [None, NOW + timedelta(days=5),
                                      datetime(2020, 1, 1), "2020-01-01"])
def test_recency_unknown_or_future_timestamp_is_neutral(updated):
    assert server._recency_weight(hit(1, age=None, updated=updated), 30, NOW) == 1.0


def test_recency_uses_utc_calendar_days():
    updated = datetime(2026, 11, 10, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    assert server._recency_weight(hit(1, age=None, updated=updated), 30, NOW) == pytest.approx(.875)


def test_recency_strong_relevance_still_wins(retrieval, monkeypatch):
    monkeypatch.setattr(server, "_recency_now", lambda: NOW)
    old, fresh = hit(1, age=30000), hit(2)
    assert search_with(retrieval, [old, fresh], [old], recency_half_life_days=30) == [1, 2]


def test_recency_leaves_non_time_sensitive_order_unchanged(retrieval, monkeypatch):
    monkeypatch.setattr(server, "_recency_now", lambda: NOW)
    old, fresh = hit(1, "evergreen", age=1000), hit(2, "runnable")
    assert search_with(retrieval, [old, fresh], [old, fresh],
                       recency_half_life_days=1) == [1, 2]


@pytest.mark.parametrize("bad", [-1, 3651, True, 1.5, None, "30", float("nan")])
def test_recency_invalid_half_life_fails_before_io(retrieval, bad):
    _, _, connect, embed = retrieval
    with pytest.raises(ValueError):
        server.search("fixture", recency_half_life_days=bad)
    connect.assert_not_called()
    embed.assert_not_called()


def test_recency_keeps_retrieval_and_response_contract(retrieval, monkeypatch):
    conn, cursor, connect, embed = retrieval
    monkeypatch.setattr(server, "_recency_now", lambda: NOW)
    note = hit(1, age=30)
    cursor.fetchall.side_effect = [[note], [note]]
    result = server.brain_search("fixture", k=2, category="Notes", node_type="point-in-time",
                                 recency_half_life_days=30)
    assert result == [server._hit(note)]
    embed.assert_called_once_with("fixture")
    connect.assert_called_once_with()
    conn.close.assert_called_once()
    a, b = cursor.execute.call_args_list
    assert a.args[1] == ["Notes", "point-in-time", [0.1], 30]
    assert b.args[1] == ["fixture", "Notes", "point-in-time", "fixture", 30]
    assert all("node_type = %s" in c.args[0] for c in (a, b))


def test_recency_mcp_schema_and_actual_dispatch(retrieval, monkeypatch):
    _, cursor, _, _ = retrieval
    monkeypatch.setattr(server, "_recency_now", lambda: NOW)
    old, fresh = hit(1, age=180), hit(2)
    cursor.fetchall.side_effect = [[old, fresh], [old, fresh]]
    async def run():
        tools = await server.mcp.list_tools()
        tool = next(t for t in tools if t.name == "brain_search")
        assert "recency_half_life_days" not in tool.inputSchema["required"]
        assert tool.inputSchema["properties"]["recency_half_life_days"]["default"] == 0
        result = await server.mcp.call_tool("brain_search", {"query":"fixture", "k":1,
                                                            "recency_half_life_days":30})
        assert "Note 2" in str(result) and "Note 1" not in str(result)
    asyncio.run(run())


@pytest.mark.parametrize("bad", [True, "30", 30.0, -1, 3651, 1.5, None])
def test_recency_mcp_rejects_invalid_json_values_before_search(monkeypatch, bad):
    from mcp.server.fastmcp.exceptions import ToolError

    search = Mock(return_value=[])
    monkeypatch.setattr(server, "search", search)
    with pytest.raises(ToolError):
        asyncio.run(server.mcp.call_tool("brain_search", {"query": "fixture",
                                                         "recency_half_life_days": bad}))
    search.assert_not_called()


def test_recency_cli_option_and_default(monkeypatch):
    search = Mock(return_value=[])
    monkeypatch.setattr(server, "search", search)
    monkeypatch.setattr(cli.sys, "argv", ["cli.py", "search", "fixture"])
    cli.main()
    assert search.call_args.kwargs["recency_half_life_days"] == 0
    monkeypatch.setattr(cli.sys, "argv", ["cli.py", "search", "fixture",
                                         "--recency-half-life-days", "30"])
    cli.main()
    assert search.call_args.kwargs["recency_half_life_days"] == 30


def test_recency_web_api_parameter_and_default(monkeypatch):
    search = Mock(return_value=[])
    monkeypatch.setattr(server, "search", search)
    assert web.api_search("fixture") == []
    assert search.call_args.kwargs["recency_half_life_days"] == 0
    assert web.api_search("fixture", recency_half_life_days=30) == []
    assert search.call_args.kwargs["recency_half_life_days"] == 30


def test_recency_default_matches_original_fusion_for_seeded_candidate_sets(retrieval, monkeypatch):
    from random import Random

    clock = Mock(side_effect=AssertionError("disabled recency must not read the clock"))
    monkeypatch.setattr(server, "_recency_now", clock)
    rng = Random(20261209)
    notes = [hit(i, rng.choice(["note", "hub", "point-in-time", "evergreen", "runnable"]),
                 age=rng.randrange(1000)) for i in range(1, 21)]
    for _ in range(20):
        vector = rng.sample(notes, rng.randrange(0, 21))
        text = rng.sample(notes, rng.randrange(0, 21))
        k = rng.randrange(1, 21)
        scores = {}
        for rows in (vector, text):
            for rank, row in enumerate(rows):
                scores[row["id"]] = scores.get(row["id"], 0.0) + 1.0 / (60 + rank)
        expected = sorted(scores, key=scores.get, reverse=True)[:k]
        assert search_with(retrieval, vector, text, k=k) == expected
        assert search_with(retrieval, vector, text, k=k,
                           recency_half_life_days=0) == expected
    clock.assert_not_called()


def test_recency_cli_invalid_range_stops_before_search(monkeypatch):
    search = Mock(side_effect=AssertionError("invalid input must not search"))
    monkeypatch.setattr(server, "search", search)
    monkeypatch.setattr(cli.sys, "argv", ["cli.py", "search", "fixture",
                                         "--recency-half-life-days", "-1"])
    with pytest.raises(SystemExit, match="0 to 3650"):
        cli.main()
    search.assert_not_called()


def test_recency_http_validation_and_forwarding(monkeypatch):
    from fastapi.testclient import TestClient

    search = Mock(return_value=[])
    monkeypatch.setattr(server, "search", search)
    # No lifespan (which would initialize a database and warm the model).
    client = TestClient(web.app)
    assert client.get("/api/search", params={"q": "fixture"}).json() == []
    assert search.call_args.kwargs["recency_half_life_days"] == 0
    assert client.get("/api/search", params={"q": "fixture",
                                           "recency_half_life_days": 30}).json() == []
    assert search.call_args.kwargs["recency_half_life_days"] == 30
    search.reset_mock()
    for bad in ("-1", "3651", "1.5", "bad"):
        response = client.get("/api/search", params={"q": "fixture",
                                                   "recency_half_life_days": bad})
        assert response.status_code == 422
    search.assert_not_called()
