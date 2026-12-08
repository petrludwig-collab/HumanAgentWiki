"""Offline structural lint regressions. Only synthetic registered notes are read."""
import asyncio
import os
from unittest.mock import MagicMock, Mock

import pytest

import server


def audit(tmp_path, notes, *, limit=50, missing=()):
    from brain_lint import audit_notes
    for name, body in notes.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return audit_notes(tmp_path, sorted(set(notes) | set(missing)), limit=limit)


def test_lint_ignores_markdown_code_spans_and_blocks(tmp_path):
    result = audit(tmp_path, {"a.md": """[[valid]] and [[missing|alias]]

`[[inline-code]]` and ``[[double-code]]``

```python
[[fenced-code]]
```

~~~text
[[tilde-code]]
~~~

    [[indented-code]]

> ```
> [[quoted-code]]
> ```

\\[[escaped]] and ![[image.png]]
""", "valid.md": "note"})
    assert result["complete"]
    assert result["broken"] == [{"file": "a.md", "target": "missing"}]
    assert result["orphans"] == []


def test_lint_resolves_title_unicode_path_alias_heading_and_extension(tmp_path):
    result = audit(tmp_path, {
        "a.md": "[[Žluťoučký kůň#heading|alias]] [[Folder/b.md]] [[C]] [[#local]]",
        "Folder/b.md": "---\ntitle: Žluťoučký kůň\n---\ntext",
        "c.md": "text",
    })
    assert result["complete"]
    assert result["broken"] == []
    assert result["ambiguous"] == []
    assert result["orphans"] == []


def test_lint_ambiguous_stem_not_broken_or_definite_orphan(tmp_path):
    result = audit(tmp_path, {"a.md": "[[shared]]", "x/shared.md": "x",
                              "y/shared.md": "y", "alone.md": "text"})
    assert result["broken"] == []
    assert result["ambiguous"] == [{"file":"a.md", "target":"shared",
                                    "candidates":["x/shared.md","y/shared.md"],
                                    "candidate_count":2}]
    assert result["orphans"] == ["alone.md"]


def test_lint_explicit_path_disambiguates_and_self_edges_do_not_count(tmp_path):
    result = audit(tmp_path, {"a.md": "[[x/shared]]", "x/shared.md": "[[x/shared]]",
                              "y/shared.md": "[[y/shared]]", "z.md":"[[nonexistent]]"})
    assert result["ambiguous"] == []
    assert result["orphans"] == ["y/shared.md", "z.md"]


def test_lint_ignores_virtual_category_targets(tmp_path):
    result = audit(tmp_path, {"Books/a.md": "[[Books]]", "other.md":"text"})
    assert result["broken"] == []
    assert result["orphans"] == ["Books/a.md","other.md"]


def test_lint_counts_and_report_limit_are_independent(tmp_path):
    result = audit(tmp_path, {"a.md": "[[missing1]] [[missing2]] [[missing1]]",
                              "b.md": "text"}, limit=1)
    assert result["counts"]["broken"] == 2
    assert result["counts"]["orphans"] == 2
    assert len(result["broken"]) == len(result["orphans"]) == 1
    assert result["truncated"]


def test_lint_missing_source_suppresses_definitive_findings(tmp_path):
    result = audit(tmp_path, {"a.md":"[[missing]]"}, missing=("missing.md",))
    assert not result["complete"]
    assert result["broken"] == result["orphans"] == result["ambiguous"] == []
    assert result["counts"]["broken"] is None
    assert result["errors"][0]["file"] == "missing.md"


@pytest.mark.parametrize("kind", ["file", "directory", "traversal", "fifo"])
def test_lint_never_reads_outside_or_nonregular_files(tmp_path, kind):
    from brain_lint import audit_notes
    root = tmp_path / "vault"
    root.mkdir()
    outside = tmp_path / "secret.md"
    outside.write_text("PRIVATE [[sensitive-target]]")
    if kind == "file":
        (root / "link.md").symlink_to(outside)
        name = "link.md"
    elif kind == "directory":
        (root / "link").symlink_to(tmp_path, target_is_directory=True)
        name = "link/secret.md"
    elif kind == "fifo":
        os.mkfifo(root / "pipe.md")
        name = "pipe.md"
    else:
        name = "../secret.md"
    result = audit_notes(root, [name])
    assert not result["complete"]
    assert "sensitive-target" not in str(result)


def test_lint_size_and_scope_limits_are_explicit(tmp_path, monkeypatch):
    import brain_lint
    monkeypatch.setattr(brain_lint, "MAX_NOTE_BYTES", 10)
    result = audit(tmp_path, {"a.md":"x"*11})
    assert not result["complete"]
    monkeypatch.setattr(brain_lint, "MAX_NOTES", 1)
    result = audit(tmp_path, {"a.md":"x","b.md":"x"})
    assert not result["complete"]
    assert result["registered"] is None
    assert result["registered_at_least"] == 2


def test_lint_relative_paths_and_title_with_md_suffix(tmp_path):
    result = audit(tmp_path, {
        "folder/a.md": "[[../b]] [[./c.md]] [[Title.md]]",
        "b.md": "note",
        "folder/c.md": "note",
        "d.md": "---\ntitle: Title.md\n---\nbody",
    })
    assert result["complete"]
    assert result["broken"] == result["orphans"] == []


def test_lint_unterminated_brackets_do_not_consume_valid_link(tmp_path):
    result = audit(tmp_path, {"a.md": "[" * 5000 + " [[valid]]", "valid.md":"note"})
    assert result["complete"]
    assert result["broken"] == result["orphans"] == []


def test_lint_escaped_closing_delimiter_and_code_overlap(tmp_path):
    result = audit(tmp_path, {
        "a.md": r"[[ignore\]] [[odd\\\]] [[literal\\]] [[valid]]" + "\n"
                + "[[prefix \x60]] text\x60",
        "literal\\.md": "note",
        "valid.md": "note",
    })
    assert result["complete"]
    assert result["broken"] == result["orphans"] == []


def test_lint_obsidian_table_escaped_alias_and_backslash_parity(tmp_path):
    result = audit(tmp_path, {
        "a.md": "| Odkaz |\n| --- |\n| [[valid\\|Popis]] |\n"
                + r"[[literal\\|alias]] [[heading#section\|label]]",
        "valid.md": "note",
        "literal\\.md": "note",
        "heading.md": "note",
    })
    assert result["complete"]
    assert result["broken"] == result["orphans"] == []


def test_lint_parser_depth_limit_reports_incomplete(tmp_path):
    result = audit(tmp_path, {"a.md": "> " * 22 + "[[missing]]"})
    assert not result["complete"]
    assert result["counts"]["broken"] is None
    assert result["counts"]["orphans"] is None


def test_lint_total_link_limit_reports_incomplete(tmp_path, monkeypatch):
    import brain_lint
    monkeypatch.setattr(brain_lint, "MAX_LINK_TARGETS", 2, raising=False)
    result = audit(tmp_path, {"a.md": "[[one]] [[two]]", "b.md": "[[three]]"})
    assert not result["complete"]
    assert result["counts"]["broken"] is None


def test_lint_ambiguous_counts_even_when_samples_truncated(tmp_path):
    result = audit(tmp_path, {"a.md": "[[same]]", "b.md": "[[same]]",
                              "x/same.md": "note", "y/same.md": "note"}, limit=1)
    assert result["complete"]
    assert result["counts"]["ambiguous"] == 2
    assert len(result["ambiguous"]) == 1
    assert result["orphans"] == []
    assert result["truncated"]


def test_lint_bracket_and_total_byte_limits_fail_closed(tmp_path, monkeypatch):
    import brain_lint
    monkeypatch.setattr(brain_lint, "MAX_BRACKETS_PER_NOTE", 2)
    result = audit(tmp_path, {"a.md": "[[one]] [[two]]"})
    assert not result["complete"]
    assert result["counts"]["broken"] is None
    monkeypatch.setattr(brain_lint, "MAX_BRACKETS_PER_NOTE", 100)
    monkeypatch.setattr(brain_lint, "MAX_TOTAL_BYTES", 10)
    result = audit(tmp_path, {"a.md": "123456", "b.md": "123456"})
    assert not result["complete"]
    assert result["scanned"] == 1
    assert result["counts"]["orphans"] is None


def test_lint_invalid_limit_fails_before_database(monkeypatch):
    connect = Mock(side_effect=AssertionError("must validate first"))
    monkeypatch.setattr(server, "connect", connect)
    for value in (0, 101, True, 1.5):
        with pytest.raises(ValueError):
            server.brain_lint(value)
    connect.assert_not_called()


def test_lint_mcp_is_read_only_and_registered(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("[[missing]]")
    conn = MagicMock()
    cursor = conn.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("a.md",)]
    monkeypatch.setattr(server, "NOTES_DIR", str(tmp_path))
    monkeypatch.setattr(server, "connect", Mock(return_value=conn))
    monkeypatch.setattr(server, "embed", Mock(side_effect=AssertionError("no embedding")))
    assert server.brain_lint()["broken"] == [{"file":"a.md","target":"missing"}]
    assert "SELECT file FROM files" in cursor.execute.call_args.args[0]
    conn.__exit__.assert_called_once()
    assert any(t.name == "brain_lint" for t in asyncio.run(server.mcp.list_tools()))
    response = asyncio.run(server.mcp.call_tool("brain_lint", {"limit": 1}))
    assert "missing" in str(response)
    assert (tmp_path / "a.md").read_text() == "[[missing]]"
