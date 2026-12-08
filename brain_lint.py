"""Read-only structural audit of the registered Markdown notes.

Use original sources rather than chunks: a chunk boundary can cut a wikilink
or fence in half. Do not modify the index, notes or graph.
"""
import os
import posixpath
import re
import stat
import unicodedata
from collections import defaultdict

from markdown_it import MarkdownIt

import index

MAX_NOTES = 10000
MAX_NOTE_BYTES = 1000000
MAX_TOTAL_BYTES = 32000000
MAX_LINK_TARGETS = 100000
MAX_BRACKETS_PER_NOTE = 10000
_WIKILINK = re.compile(r"(!)?\[\[([^\[\]\r\n`]+)\]\]")


class _IncompleteAudit(ValueError):
    """A fixed, safe diagnostic for an incomplete structural audit."""


def validate_limit(limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")


def _wikilink_rule(state, silent):
    # Match only the current candidate, without searching past another bracket
    # or newline for a closing marker on every failed opening delimiter.
    match = _WIKILINK.match(state.src, state.pos, state.posMax)
    if match is None:
        return False
    body = match[2]
    # An odd run of backslashes escapes the first closing bracket.
    # Backticks are excluded by the pattern so a candidate cannot consume
    # a closing delimiter inside a Markdown code span.
    if (len(body) - len(body.rstrip("\\"))) % 2:
        return False
    if not silent:
        token = state.push("haw_embed" if match[1] else "haw_wikilink", "", 0)
        token.content = body
    state.pos = match.end()
    return True


def _link_target(body):
    target, separator, _ = body.partition("|")
    # Obsidian table cells escape the alias pipe. Drop only the escaping
    # backslash, preserving pairs that represent a literal backslash.
    if separator and (len(target) - len(target.rstrip("\\"))) % 2:
        target = target[:-1]
    return target.split("#", 1)[0].replace("\\\\", "\\").strip()


def _links(body, parser):
    if body.count("[") > MAX_BRACKETS_PER_NOTE:
        raise _IncompleteAudit("Markdown bracket limit exceeded")
    targets = set()
    depth_limit = parser.options["maxNesting"] - 1
    for block in parser.parse(body):
        # markdown-it can skip the tail at its maximum block nesting level.
        # Treat proximity to that boundary as incomplete, not an empty graph.
        if block.level >= depth_limit:
            raise _IncompleteAudit("Markdown nesting limit reached")
        for token in block.children or []:
            if token.level >= depth_limit:
                raise _IncompleteAudit("Markdown nesting limit reached")
            if token.type == "haw_wikilink":
                target = _link_target(token.content)
                if target:
                    targets.add(target)
    return targets


def _key(value):
    return unicodedata.normalize("NFC", value).casefold()


def _without_md(value):
    return value[:-3] if value.lower().endswith(".md") else value


def _read_note(root_fd, file):
    """Walk relative components using pinned descriptors; never follow symlinks."""
    parts = file.split("/")
    if (not file.endswith(".md") or any(p in ("", ".", "..", ".git", ".obsidian",
                                                "node_modules") for p in parts)
            or "\0" in file):
        raise ValueError("invalid registered Markdown path")
    directory = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("not a regular note file")
            if info.st_size > MAX_NOTE_BYTES:
                raise ValueError("note exceeds size limit")
            raw = stream.read(MAX_NOTE_BYTES + 1)
            if len(raw) > MAX_NOTE_BYTES:
                raise ValueError("note exceeds size limit")
            after = os.fstat(stream.fileno())
            if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("note changed while reading")
            return raw.decode("utf-8"), len(raw)
    finally:
        os.close(directory)


def _report(limit, registered, scanned, errors, broken=(), ambiguous=(), orphans=(),
            finding_counts=None):
    complete = not errors
    groups = dict(broken=broken, ambiguous=ambiguous, orphans=orphans, errors=errors)
    counts = {name: len(items) if complete or name == "errors" else None
              for name, items in groups.items()}
    if complete and finding_counts is not None:
        counts.update(finding_counts)
    return dict(complete=complete, registered=registered, scanned=scanned,
                counts=counts,
                truncated=any(count is not None and count > limit for count in counts.values()),
                **{name: list(items[:limit]) for name, items in groups.items()})


def audit_notes(root, files, limit=50):
    """Audit the current source for each registered file, not unindexed notes.

    Unknown targets are unresolved within this registry, not necessarily
    missing from the entire vault. A partial read cannot prove broken/orphan
    status, so suppress findings when any registered source cannot be checked.
    """
    validate_limit(limit)
    files = sorted(set(files))
    if len(files) > MAX_NOTES:
        report = _report(limit, None, 0, [{"file": None, "reason": "note limit exceeded"}])
        report["registered_at_least"] = len(files)
        return report
    parser = MarkdownIt("commonmark")
    parser.inline.ruler.before("link", "haw_wikilink", _wikilink_rule)
    paths, names = defaultdict(set), defaultdict(set)
    categories = set()
    targets_by_file, errors = {}, []
    total_bytes = 0
    total_targets = 0
    if files:
        try:
            root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return _report(limit, len(files), 0, [{"file": None, "reason": "vault unavailable"}])
        try:
            for file in files:
                try:
                    raw, size = _read_note(root_fd, file)
                    total_bytes += size
                    if total_bytes > MAX_TOTAL_BYTES:
                        errors.append({"file": None, "reason": "total byte limit exceeded"})
                        break
                    fm, body = index.parse_frontmatter(raw)
                    targets = _links(body, parser)
                    total_targets += len(targets)
                    if total_targets > MAX_LINK_TARGETS:
                        raise _IncompleteAudit("distinct link target limit exceeded")
                    targets_by_file[file] = targets
                    paths[_key(_without_md(file))].add(file)
                    names[_key(_without_md(posixpath.basename(file)))].add(file)
                    title = fm.get("title", "").strip()
                    if title:
                        names[_key(_without_md(title))].add(file)
                    folder = file.split("/", 1)[0] if "/" in file else os.path.basename(
                        os.path.abspath(root))
                    raw_category = fm.get("category") or fm.get("project") or folder
                    if raw_category.strip().lower() == "uncategorized":
                        raw_category = fm.get("project") or folder
                    categories.update(_key(c) for c in (folder, raw_category,
                                                        index.category_label(raw_category)) if c)
                except _IncompleteAudit as error:
                    errors.append({"file": file, "reason": str(error)})
                    break
                except (OSError, ValueError) as error:
                    # Once incomplete, stop rather than repeatedly reading
                    # invalid sources. Never expose absolute paths or errors.
                    errors.append({"file": file, "reason": type(error).__name__})
                    break
        finally:
            os.close(root_fd)
    if errors:
        return _report(limit, len(files), len(targets_by_file), errors)
    broken, ambiguous = [], []
    finding_counts = dict(broken=0, ambiguous=0)
    connected = set()
    seen_candidate_groups = set()
    for file, targets in targets_by_file.items():
        for target in sorted(targets):
            if "/" in target:
                path = target
                if path.startswith(("./", "../")):
                    path = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
                candidates = paths.get(_key(_without_md(path)), set())
            else:
                candidates = names.get(_key(_without_md(target)), set())
            if len(candidates) == 1:
                other = next(iter(candidates))
                if file != other:
                    connected.update((file, other))
            elif candidates:
                # A possible edge is not a proven orphan, even if ambiguous.
                connected.add(file)
                group = id(candidates)  # mapping sets remain alive for the audit
                if group not in seen_candidate_groups:
                    connected.update(candidates)
                    seen_candidate_groups.add(group)
                finding_counts["ambiguous"] += 1
                if len(ambiguous) < limit:
                    ambiguous.append(dict(file=file,
                                          target=target if len(target) <= 300 else target[:299] + "…",
                                          candidates=sorted(candidates)[:10],
                                          candidate_count=len(candidates)))
            elif _key(target) not in categories:
                finding_counts["broken"] += 1
                if len(broken) < limit:
                    broken.append(dict(file=file,
                                       target=target if len(target) <= 300 else target[:299] + "…"))
    orphans = sorted(set(files) - connected)
    return _report(limit, len(files), len(targets_by_file), [], broken, ambiguous,
                   orphans, finding_counts=finding_counts)
