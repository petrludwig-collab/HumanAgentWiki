# Changelog

All notable changes to HumanAgentWiki are recorded here. Format based on
[Keep a Changelog](https://keepachangelog.com/), and this project aims to follow
[Semantic Versioning](https://semver.org/).

## Unreleased

### Fixed
- Newly generated Linux reboot keepers verify the saved PID against the exact
  wiki checkout and service rather than accepting an unrelated live process.
  Unreadable ownership is reported without launching a duplicate. No process
  is killed by this check.

## [1.2.4] - 2026-10-21

### Fixed
- Linux without an NVIDIA GPU installs the CPU build of PyTorch instead of several GB of CUDA
  libraries it can never use (an explicit `PIP_INDEX_URL` / `PIP_EXTRA_INDEX_URL` still wins).
- A failed `swapon` (e.g. on LXC/OpenVZ hosts) no longer leaves a 4 GB `/swapfile` behind.
- If the MCP server exits during model warmup, the installer stops waiting at once instead of
  after 5 minutes. The reboot keeper is now written before that wait, so a crash during the
  first start is retried by cron.

## [1.2.3] - 2026-10-21

### Fixed
- After a reboot the agents start before the wiki MCP has loaded and would run without the
  wiki until their next restart. The Linux keeper now waits until the MCP answers and then
  restarts running agents through Agents Monitoring (only right after boot, never mid-day).

## [1.2.2] - 2026-10-21

### Fixed
- Running Codex / Claude Code agents are restarted only after the wiki MCP answers a real
  `initialize` request. 1.2.1 restarted them before the MCP server was even started, so they
  came back without the wiki.
- On Linux the installer can keep MCP and web running after a reboot (user crontab, checked
  every minute, no root). Before, the wiki silently stopped at the next server restart.

## [1.2.1] - 2026-10-21

### Changed
- After wiring the MCP server, the installer offers to restart running Codex / Claude Code
  agents through Agents Monitoring (`agentsmon restart --all`, 0.3.11+), resuming the same
  conversation, so they load the wiki without a manual restart. Older setups keep the hint.

## [1.2.0] - 2026-10-18

### Added
- Unprivileged headless macOS keeper with explicit database paths, UTF-8 locale,
  authenticated non-loopback web access and loopback-only MCP.
- Generic read-only Agentsmon service module with bounded HTTP/MCP/database
  checks, explicit empty-wiki policy and idempotent configuration registration.
- `selftest --allow-empty` for intentionally empty wikis without hiding unindexed notes.
- `HAW_PREPARE_ONLY=1` and explicit note-directory/seed options for supervised installs.

### Fixed
- Re-running the installer preserves the database, embedding model and notes;
  dimension mismatch stops without deleting existing index tables.
- Configuration values are read as data, not executed as shell commands.
- Existing installations stop before agent/service changes and request a scoped
  supervisor restart; new installations never kill other wiki processes by name.
- Generic English release documentation and monitoring messages.

## [1.1.0] - 2026-08-19

Fresh-install fixes reported by the community, plus several retrieval and graph
improvements. Verified end-to-end on a clean Ubuntu 22.04.

### Added
- **Long notes are no longer truncated before embedding.** Overlong sections are split into
  overlapping token windows (each within the model's limit) and every window is embedded, so
  text deep inside a long note is now searchable. New `EMBED_MAX_TOKENS` cap. (#16, from #5)
- **Note staleness date.** `brain_search` and `brain_get` return each note's `updated`
  (YYYY-MM-DD) so an agent can tell fresh notes from months-old ones. (#17, from #2)
- **`brain_write` MCP tool.** Agents can now create or update notes (not just read): writes a
  Markdown file, git-commits it, and re-indexes it, with same-title de-duplication and path
  safety (rejects `../` traversal, stays inside `NOTES_DIR`). (#18, from #2)
- **Graph: a hub note titled like its category becomes the category node** — one node per
  category instead of a duplicate `cat:` node. (#15)
- **Graph: per-category visibility toggle** (🌐/🚫 in the legend) to hide a large folder from
  the 3D view while keeping it in search. Persisted in `category_meta.graph_excluded`. (#15)

### Fixed
- **Fresh install crashed on `mcp` 2.0.** `mcp>=1.2` resolved to 2.0.0, where
  `mcp.server.fastmcp` was removed. Pinned `mcp>=1.2,<2` and guarded the import so a stray
  2.x no longer takes down the web UI and MCP server. (#14, closes #9/#11/#12)
- **`install.sh` finished "green" without pgvector.** It now fails loudly with an actionable
  message (PGDG apt repo / Docker) instead of leaving a broken install. (#14, closes #10)
- **`install.sh` could abort with `USER: unbound variable`** under `set -u` in cron / minimal
  shells. `$USER` is now defaulted. (#14)
- **False `(unresolved)` graph nodes.** `[[wikilink|alias]]` / `[[wikilink#heading]]` targets
  are now stripped to the note name before matching. (#14)
- **`test_category_of` was environment-dependent**, failing the suite 11/12. (#14, closes #6)
- **Runs on Python 3.9 again.** Replaced 3.10-only `X | None` annotations in `web.py` with
  `Optional[...]` so the web UI imports on 3.9 interpreters.

## [1.0.0] - 2026-06-18

Initial engine: local hybrid semantic + keyword search over Markdown notes
(PostgreSQL + pgvector + a multilingual embedder), an MCP server exposing
`brain_search` / `brain_get` / `brain_neighbors`, a 3D graph web UI with inline
editing, and a one-shot `install.sh`.
