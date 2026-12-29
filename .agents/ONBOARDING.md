# AGENTS.md — ONBOARDING

Read this when starting a new session. After first read, only revisit when
project structure or tooling changes significantly.

## Project

Serve named sets of agent skills (skillsets) over the Model Context Protocol.
Configuration uses `config-hierarchy`'s mise-style layout for the application name
`skillsets`: project `skillsets.toml` / `.skillsets.toml` / `.config/skillsets/*`, then
`~/.config/skillsets/*`, with local `config.toml` variants read first and `conf.d`
fragments in reverse alphabetical order. The package owns the file names and the
write targets. Every file merges into one set of **skillsets** (`[skillsets.<name>]`:
git or local sources, optionally including other skillsets); the closest definition of
a name wins, and `--skillset` picks the one a server offers when several can be
served. Git sources name a backend (`gh:`, `cb:`, `gl:`, or `[backends.<name>]`) or a
full URL; unprefixed paths are local and strict. Conventional `skills/` and
`skillsets/` roots, `select`/`exclude` filters, and recursive `kind = "skillsets"`
remote declarations are described in `README.md`. `sync` fetches git sources and
remote declarations into a cache and `serve` runs one MCP server for the discovered
skillset. Works with
any agent-skills repository; the reference configurations are
`examples/{basic,composed}.toml`. Skill
bodies live in those repositories — this repo owns the server, the source resolution,
and the CLI. Full docs at `README.md` or `docs/`.

## Quick start

```bash
mise dev        # install dependencies (uv sync -U --dev --all-extras --all-groups)
mise test       # run pytest with coverage (100 % gate)
mise lint       # ruff check --fix --unsafe-fixes
mise typecheck  # ty check
mise spell      # codespell
mise format     # pyreorder + ruff format + ruff import sort
mise all        # test → lint → typecheck → spell → format → format-md → docs

uv run skillsets-mcp sync --config examples/basic.toml   # fetch the git sources
uv run skillsets-mcp catalog --config examples/basic.toml  # list the skills
uv run skillsets-mcp check --config examples/basic.toml  # validate every skillset
uv run skillsets-mcp install --list gh:jr2804/sdo-skills  # inspect a repository
```

## Entry points (read these first)

| File / Section | Why |
| -------------- | --- |
| `AGENTS.md` | Root rail — rules + `.agents/` index |
| `.agents/POLICIES.md` | Boundaries, priorities, verification |
| `.agents/FILES.md` | Source-of-truth locations for this package |
| `.agents/HISTORY.md` | Past decisions and rationale |
| `examples/basic.toml` | Reference skillsets |
| `src/skillsets_mcp/config.py` | Skillset tables over `config_hierarchy` |
| `src/skillsets_mcp/sources.py` | Source syntax |
| `src/skillsets_mcp/shaping.py` | Derived skill copies: omit, patches, frontmatter |
| `src/skillsets_mcp/git.py` | dulwich wrappers — no git executable |
| `src/skillsets_mcp/install.py` | Repository probing and configuration rendering |
| `src/skillsets_mcp/manage.py` | Writing skillsets (create/edit/delete, sources, includes; scope/file targeting) |
| `pyproject.toml` | Dependencies, pytest config, build backend |
| `.copier-answers.yml` | Template answers (regenerated on `copier update`) |

## Layout

- **`src/skillsets_mcp/`** — primary package source (src layout)
- **`src/skillsets_mcp/cli/`** — Cyclopts CLI (`app.py`, `args.py`, `commands.py`)
- **`examples/`** — reference configurations (`basic.toml`, `composed.toml`)
- **`tests/`** — pytest suite (100% coverage gate)
- **`docs/`** — Zensical / MkDocs Material documentation
- **`.config/mise/`** — task runner config (`config.toml` + `conf.d/` fragments)

## CLI

| Command | Purpose |
| ------- | ------- |
| `serve` | Run the MCP server for the configured skillset (`--config`, `--cache`, `--transport`, `--host`, `--port`), cloning a missing source first |
| `catalog` | List the skills the configured skillset resolves to, cloning a missing source first |
| `check` | Validate every skillset, verify lock entries, report missing sources, duplicate skills, broken `include` lists and shadowed skillsets |
| `sync` | Update the cached git sources and remote declarations, and write `skills.lock.toml` (`--frozen` verifies without moving pins) |
| `install` | Probe a repository, render a pinned configuration and write it to `conf.d` (`--list`, `--skillset`, `--to`, `--pin`, `--ref`, `--force`) |

Configuration comes from the discovery hierarchy above, or from `--config`
(repeatable) / `SKILLSETS_CONFIG`; the cache from `--cache`, `SKILLSETS_CACHE`, or
`~/.cache/skillsets`. `serve` and `catalog` clone a source whose checkout is missing and
never update a cached one; `sync` updates the checkouts and writes the lock; `check`
reads the cache only. `--lock`/`SKILLSETS_LOCK` selects the lock file and
`--locked`/`SKILLSETS_LOCKED=1` requires verified lock entries for every strict git
source (no auto-clone); `sync --frozen` checks out the locked commits without moving
them.

## Issue tracker (beads)

Issues live in an embedded Dolt database under `.beads/` (prefix `sdo`); drive it
with `bd`. `bd` and `dolt` are mise tools (`.config/mise/config.toml`); never run
the raw `dolt` CLI against the database — it corrupts bd's journal. Sync rides
this repo's own origin as the Dolt remote: the data lives on the dedicated ref
`refs/dolt/data` (plus the helper ref `refs/heads/__dolt_remote_info__`) beside
the code branches; `bd dolt pull` / `bd dolt push`. This repo is PUBLIC, so
created issues are publicly fetchable through that ref — an explicit owner
decision (2026-11-19); never put secrets in issues. `.beads/issues.jsonl` is a
viewer export, not sync. Run `bd prime` at session start for workflow context.
Details: `.beads/README.md`.

## Where to dig deeper

- `docs/` — user-facing documentation
- `.agents/HISTORY.md` — past decisions and rationale
- Source-tree AGENTS.md files — local contracts for each area

## Available tools

MCP dev-features are enabled with `feature_groups: tracking` only — the CSVs
in `.config/mise/data/` carry all rows, with `enabled=1` on the tracking tools
(beads, dolt, beads-mcp). Nothing extra is installed until you run the
installers:

- `mise run add-skills` — installs the agent skills named in the CSVs
- `mise run add-mcp-servers <agent>` — pins enabled tools into
  `mise.local.toml` (gitignored) and registers MCP servers for `<agent>`
  (e.g. `opencode`)

⚠️ Both tasks reconcile: rows with `enabled=0` are actively removed, including
manual installs that match a CSV row.
