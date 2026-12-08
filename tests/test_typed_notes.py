"""Typed note lifecycle regressions; no actual vault, model or DB."""
import asyncio
from unittest.mock import MagicMock, Mock

import pytest

import index
import server
import web


@pytest.fixture
def vault(tmp_path, monkeypatch):
    for module in (index, server, web):
        monkeypatch.setattr(module, "NOTES_DIR", str(tmp_path))
    conn = MagicMock()
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = []
    for module in (server, web):
        monkeypatch.setattr(module, "connect", Mock(return_value=conn))
        monkeypatch.setattr(module, "_git", Mock())
    reindex = Mock(side_effect=lambda cur, paths: [index.process_file(p) for p in paths])
    monkeypatch.setattr(index, "reindex_files", reindex)
    monkeypatch.setattr(server, "embed", Mock(side_effect=AssertionError("embedding forbidden")))
    return tmp_path, conn, reindex


@pytest.mark.parametrize("kind", ["note", "hub", "evergreen", "point-in-time", "runnable"])
@pytest.mark.parametrize("body", ["short", "Intro " * 40 + "\n## Section\n" + "detail " * 50])
def test_type_propagates_to_every_chunk(vault, kind, body):
    root, _, _ = vault
    p = root / "example.md"
    p.write_text(f"---\ntitle: Example\ntype: {kind}\n---\n{body}")
    chunks = index.process_file(str(p))
    assert chunks and {c["node_type"] for c in chunks} == {kind}


@pytest.mark.parametrize("kind", ["", "custom", "HUB"])
def test_legacy_unknown_types_still_index_as_note(vault, kind):
    root, _, _ = vault
    p = root / "legacy.md"
    p.write_text(f"---\ntype: {kind}\n---\nlegacy")
    assert index.process_file(str(p))[0]["node_type"] == "note"


@pytest.mark.parametrize("kind", ["evergreen", "point-in-time", "runnable", "hub"])
def test_mcp_create_omit_update_and_reset(vault, kind):
    root, _, reindex = vault
    result = server.brain_write("Example", "first", node_type=kind)
    assert result["ok"]
    p = root / result["file"]
    assert index.process_file(str(p))[0]["node_type"] == kind
    assert server.brain_write("Example", "changed")["action"] == "updated"
    assert index.parse_frontmatter(p.read_text())[0]["type"] == kind
    assert server.brain_write("Example", "reset", node_type="note")["ok"]
    assert index.process_file(str(p))[0]["node_type"] == "note"
    assert reindex.call_count == 3


def test_mcp_omitted_update_preserves_unknown_legacy_type(vault):
    root, _, _ = vault
    p = root / "uncategorized/example.md"
    p.parent.mkdir()
    p.write_text("---\ntype: custom\n---\nold")
    assert server.brain_write("Example", "updated")["ok"]
    assert index.parse_frontmatter(p.read_text())[0]["type"] == "custom"


@pytest.mark.parametrize("kind", ["bad", "", "note\ncategory: injected", "HUB"])
def test_invalid_mcp_type_rejected_before_io(vault, kind):
    root, _, reindex = vault
    result = server.brain_write("Example", "body", node_type=kind)
    assert result["ok"] is False
    assert list(root.iterdir()) == []
    server.connect.assert_not_called()
    server._git.assert_not_called()
    reindex.assert_not_called()


def test_mcp_search_filters_and_returns_typed_notes(vault, monkeypatch):
    _, conn, _ = vault
    cursor = conn.cursor.return_value
    hit = dict(id=1, file="a.md", category="Notes", node_type="runnable",
               title="Run", links=[], text="Run this", updated_at=None)
    cursor.fetchall.side_effect = [[hit], [hit]]
    monkeypatch.setattr(server, "embed", Mock(return_value=[[0.1]]))
    result = server.brain_search("run", node_type="runnable")
    assert result[0]["node_type"] == "runnable"
    calls = cursor.execute.call_args_list
    assert len(calls) == 2
    for call in calls:
        assert "node_type = %s" in call.args[0]
    assert calls[0].args[1][0] == "runnable"
    assert calls[1].args[1][:2] == ["run", "runnable"]


def test_web_create_read_edit_and_explicit_reset(vault):
    root, _, _ = vault
    result = web.save_note(web.NoteIn(title="Example", category="Notes", text="one",
                                     node_type="runnable"))
    rel = result["file"]
    p = root / rel
    assert index.process_file(str(p))[0]["node_type"] == "runnable"
    assert web.get_note(rel)["node_type"] == "runnable"
    web.save_note(web.NoteIn(title="Example", category="Notes", text="two", file=rel))
    assert index.parse_frontmatter(p.read_text())[0]["type"] == "runnable"
    web.save_note(web.NoteIn(title="Example", category="Notes", text="three", file=rel,
                              node_type="point-in-time"))
    assert web.get_note(rel)["node_type"] == "point-in-time"
    web.save_note(web.NoteIn(title="Example", category="Notes", text="four", file=rel,
                              node_type="note"))
    assert web.get_note(rel)["node_type"] == "note"


def test_web_legacy_unknown_metadata_preserved_on_omitted_update(vault):
    root, _, _ = vault
    p = root / "legacy.md"
    p.write_text("---\ntitle: Legacy\ntype: custom\nowner: Alex\n---\nold")
    web.save_note(web.NoteIn(title="Legacy", category="Notes", text="updated", file="legacy.md"))
    fm, _ = index.parse_frontmatter(p.read_text())
    assert fm["type"] == "custom" and fm["owner"] == "Alex"
    assert web.get_note("legacy.md")["node_type"] == "note"


def test_web_invalid_type_rejected_before_io(vault):
    root, _, reindex = vault
    with pytest.raises(Exception) as err:
        web.save_note(web.NoteIn(title="Example", category="Notes", text="body",
                                  node_type="bad\ncategory: injected"))
    assert "node_type" in str(err.value)
    assert list(root.iterdir()) == []
    web.connect.assert_not_called()
    web._git.assert_not_called()
    reindex.assert_not_called()


def test_mcp_schema_allows_omission(vault):
    tools = asyncio.run(server.mcp.list_tools())
    tool = next(t for t in tools if t.name == "brain_write")
    assert "node_type" not in tool.inputSchema["required"]
    assert tool.inputSchema["properties"]["node_type"]["default"] is None
