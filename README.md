# Skillsets MCP

<p align="center">
  <img src="https://raw.githubusercontent.com/jr2804/skillsets-mcp/main/assets/readme/banner.png" alt="skillsets-mcp — named sets of agent skills served over MCP" width="100%">
</p>

Serve named sets of agent skills (**skillsets**) over the
[Model Context Protocol](https://modelcontextprotocol.io), so an MCP host can read them
without copying them into every project.

<p align="center">
  <a href="#"><img alt="Python 3.14+" src="https://img.shields.io/badge/python-3.14%2B-3776ab?logo=python"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <a href="https://github.com/jr2804/skillsets-mcp/actions"><img alt="CI" src="https://github.com/jr2804/skillsets-mcp/actions/workflows/ci.yml/badge.svg"></a>
</p>

## What problem does this solve?

Agent skills are directories with a `SKILL.md`. Once a project has a few, they get
copied into it — `.agents/skills/<name>/SKILL.md` for one host,
`.claude/skills/<name>/SKILL.md` for the next — and the copies drift apart. The skills
are fine; keeping N projects × M hosts in step is not.

A **skillset** is a configuration file that names **groups** of skill sources and
selects the ones one server exposes. `skillsets-mcp serve` offers them over MCP, so a
host reads the skills where they already live: nothing is copied into the project, and a
fix lands once in the repository that owns the skill instead of in every copy. Hosts
that implement the MCP Skills extension (`skills/list`, `skills/get`,
`skill://<name>/SKILL.md` resources) see the skills natively; every other host calls
`list_skills()` for the catalogue and `read_skill(name, path="SKILL.md")` for one file.

Skill content is not in this repository. **This is not a skills library** — any
agent-skills repository works, as a git source (`owner/repo/sub/dir`) or a local path.
The tutorial uses fictional repositories; the `jr2804/sdo-skills` reference below is
real.

## Connect an MCP host

[`jr2804/sdo-skills`](https://github.com/jr2804/sdo-skills) publishes three ready-made
skillsets in its `skillsets/` directory — `groups.toml` defines the groups once and
`etsi.toml`, `3gpp.toml` and `itut.toml` each declare one skillset:

```toml
# sdo-skills/skillsets/groups.toml (excerpt)
[groups.common]
sources = ["jr2804/sdo-skills/skills/common"]

[groups.3gpp]
sources = ["jr2804/sdo-skills/skills/3gpp"]
```

```toml
# sdo-skills/skillsets/3gpp.toml
[skillsets.3gpp]
title = "3GPP Writer"
description = "The 3GPP writing skills of jr2804/sdo-skills."
groups = ["common", "3gpp"]
```

Point a host at that directory and the merge is visible to it. `sync` materialises every
git source of the configuration under `~/.cache/skillsets`; `serve`, `catalog` and
`check` then read that cache and never fetch:

```console
$ uvx skillsets-mcp sync --config ~/src/sdo-skills/skillsets
synced jr2804/sdo-skills/skills/common at 98341b3ee8c0
synced jr2804/sdo-skills/skills/etsi at 98341b3ee8c0
synced jr2804/sdo-skills/skills/3gpp at 98341b3ee8c0
synced jr2804/sdo-skills/skills/itut at 98341b3ee8c0
synced https://forge.etsi.org/rep/reimes/etsi-portal-tool at 6d708edfaa45
lock: /home/me/.cache/skillsets/skills.lock.toml
```

`--skillset` is required here because the directory declares three. Each skillset is
one server; Claude Code (`.mcp.json`) takes the same `mcpServers` shape that `install`
prints for its generated file:

```json
{
  "mcpServers": {
    "jr2804-sdo-skills-3gpp": {
      "command": "uvx",
      "args": [
        "skillsets-mcp", "serve",
        "--config", "/home/me/src/sdo-skills/skillsets",
        "--skillset", "3gpp"
      ]
    },
    "jr2804-sdo-skills-etsi": {
      "command": "uvx",
      "args": [
        "skillsets-mcp", "serve",
        "--config", "/home/me/src/sdo-skills/skillsets",
        "--skillset", "etsi"
      ]
    }
  }
}
```

One entry per skillset — OpenCode spells the same servers differently (`"mcp"`,
`"type": "local"`) and is shown under [Host configuration](#host-configuration). To skip
the checkout entirely, `install` writes a self-contained, pinned copy of those tables
into your global configuration and prints a fragment you can paste: see
[Install from a repository](#install-from-a-repository).

With this configuration the `3gpp` skillset serves 13 skills — the five `sdo-*` skills
of `common` and the eight `3gpp-*` ones. The fifth `synced` line is
`groups.etsi-tools`, an optional source; had it been unreachable, `sync` would have
printed `skipped optional …` and carried on instead of failing. `sync` records every
commit in `skills.lock.toml`, and `serve`, `catalog` and `check` read that lock and the
cache, never the network:

```console
$ uvx skillsets-mcp catalog --config ~/src/sdo-skills/skillsets --skillset 3gpp
skillset 3gpp — 13 skills
  sdo-docx                         Formatting conventions and safe editing operations for .docx deliverables in standards work. Use
  sdo-drafting                     Deliverable drafting for ETSI, 3GPP and ITU-T standards documents: skeleton and template selecti
  [… 11 more, one line per skill …]
```

`sync` is the only command that fetches, so `serve` on a cold cache stops with
`error: source 'jr2804/sdo-skills/skills/common' is not synced — run skillsets-mcp sync`
instead of cloning behind your back.

## Contents

- [What problem does this solve?](#what-problem-does-this-solve)
- [Connect an MCP host](#connect-an-mcp-host)
- [Why skillsets?](#why-skillsets)
- [Tutorial](#tutorial)
  - [1. Serve a single skill](#1-serve-a-single-skill)
  - [2. Collect skills into a group](#2-collect-skills-into-a-group)
  - [3. Compose groups](#3-compose-groups)
  - [4. Declare several skillsets](#4-declare-several-skillsets)
  - [5. Split the configuration across files](#5-split-the-configuration-across-files)
  - [6. Sync once, serve offline](#6-sync-once-serve-offline)
  - [Source syntax](#source-syntax)
- [Configuration discovery](#configuration-discovery)
- [Install from a repository](#install-from-a-repository)
- [Host configuration](#host-configuration)
- [Commands](#commands)
- [Development](#development)
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [CI/CD](#cicd)
- [License](#license)

## Why skillsets?

Copying a skill into each project works for one tool in one repository, but not for
several projects, tools and hosts — [the problem above](#what-problem-does-this-solve).
A skillset configuration fixes it:

- **One source of truth.** Skills stay in their own repositories. Every project points
  at the same source, so an update lands everywhere instead of drifting between copies.
- **Enable sets, not a pile of files.** A skillset selects the groups a server exposes;
  unused skills stay out of the context without being deleted or moved.
- **Composition instead of duplication.** A shared group is defined once and referenced
  by every skillset that needs it. Groups can contain other groups, and each group
  expands exactly once even when several paths reach it.
- **Subfolders are first-class.** A source may be one skill directory, a repository
  subdirectory, or a whole tree. Containers are scanned up to three levels and the
  shallowest `SKILL.md` wins — no flattening, symlinking or renaming.
- **Per-project overrides without forks.** Commit `skillsets.toml` for the team and put
  personal additions in `skillsets.local.toml`, which stays out of git.
- **Reproducible and offline-friendly.** Git sources are pinned by commit in
  `skills.lock.toml`; `sync` is the only command that fetches, and `serve`,
  `catalog` and `check` then read the local cache only.
- **Host-agnostic.** One MCP server per skillset works with any MCP host; hosts that
  implement the skills extension see the skills natively, the rest use the two tools.
  The same repositories remain normal skills repositories — `npx skills add` still
  works — so you do not have to choose between the two worlds.

## Tutorial

The steps build on each other. Each shows the configuration and the command to try it.

### 1. Serve a single skill

A **group** lists **sources**. The smallest useful configuration points one group at a
directory that contains a single `SKILL.md`:

```text
my-project/
├── skillsets.toml
└── skills/
    └── release-notes/
        └── SKILL.md
```

```toml
# skillsets.toml
[groups.demo]
sources = ["./skills/release-notes"]

[skillset]
name = "release-notes"
groups = ["demo"]
```

`catalog` resolves the configuration without starting the server, and `serve` starts
it on stdio:

```console
$ skillsets-mcp catalog
skillset release-notes — 1 skills
  release-notes                    Write release notes from a commit range.

$ skillsets-mcp serve
serving 1 skills for skillset release-notes over stdio
```

A local path needs no sync. Point the source at `./skills` instead and the directory
becomes a *container*: every `SKILL.md` below it (up to three levels) is discovered.

### 2. Collect skills into a group

A group is the unit you enable or disable. Add more sources to it:

```toml
[groups.writing]
sources = [
  "./skills/release-notes",
  "./skills/changelog",
  "acme/skill-library/skills/editorial",
]
```

If the `[skillset]` omits `groups`, it uses every group in the configuration. As the
configuration grows, name the groups you want:

```toml
[skillset]
title = "Writing"
groups = ["writing"]
```

### 3. Compose groups

A group may reference other groups as well as sources:

```toml
[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[groups.writing]
groups = ["shared"]
sources = ["./skills/release-notes", "./skills/changelog"]

[skillset]
groups = ["writing"]
```

Resolution is deterministic:

1. Referenced groups come first, in the order they are listed, then the group's own
   sources.
2. Every group expands once. A diamond (`a` and `b` both reference `base`) is fine.
3. Referencing the same group twice in one list, referencing an unknown group, or a
   cycle (`a` → `b` → `a`) is an error.
4. Skill names must be unique across the expanded groups. A duplicate is an error that
   names both sources — silence would hide a collision between two repositories.

### 4. Declare several skillsets

Replace the single `[skillset]` with named `[skillsets.<name>]` tables. Each one is a
complete selection:

```toml
[skillsets.writing]
title = "Writing"
description = "Shared skills plus the writing sources."
groups = ["shared", "writing"]

[skillsets.minimal]
title = "Minimal"
groups = ["shared"]
```

One MCP process serves exactly one skillset:

```console
$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio

$ skillsets-mcp catalog --skillset minimal
skillset minimal — 2 skills
```

When only one skillset is declared, the flag is optional. When several are declared,
`serve` and `catalog` ask for `--skillset`; `check` resolves all of them. Use
`--skillset` as soon as there is a choice — it makes the server's contents explicit in
the host configuration.

### 5. Split the configuration across files

Groups and skillsets do not have to live in one file. A project can use a
`.config/skillsets/conf.d/` tree, the same way mise does:

```text
my-project/
└── .config/
    └── skillsets/
        ├── config.toml
        └── conf.d/
            ├── 10-groups.toml
            ├── 20-writing.toml
            └── 30-minimal.toml
```

```toml
# .config/skillsets/conf.d/10-groups.toml — defined once, used everywhere
[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[groups.writing]
groups = ["shared"]
sources = ["./skills/release-notes"]
```

```toml
# .config/skillsets/conf.d/20-writing.toml
[skillsets.writing]
groups = ["writing"]
```

```toml
# .config/skillsets/conf.d/30-minimal.toml
[skillsets.minimal]
groups = ["shared"]
```

Every file is merged into one configuration:

- **Groups** join one pool. Defining the same group in two files is an error, so a
  group has exactly one definition.
- **`[skillsets.<name>]`** may appear in several files; the definition closest to the
  project wins, and `check` lists the overridden ones.
- **`[skillset]`** is the single default skillset and follows the same closest-wins
  rule.

The same mechanism gives you personal overrides: keep the shared `skillsets.toml` in
git and add `skillsets.local.toml` with extra groups or a different selection.

### 6. Sync once, serve offline

Git sources are fetched explicitly:

```console
$ skillsets-mcp sync
synced acme/skill-library/skills/shared at 3f2c1ab9d7e4
lock: /home/me/.cache/skillsets/skills.lock.toml

$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio
```

`sync` writes one shallow checkout per repository and ref under
`~/.cache/skillsets` (`--cache` or `SKILLSETS_CACHE` override it) and records the
resolved commits in `skills.lock.toml`. `serve`, `catalog` and `check` only read
the cache, so a laptop can start the server without network access; an unsynced
repository fails with an instruction to run `sync`.

### Source syntax

A source is one of:

- `owner/repo`, optionally `owner/repo@ref` and `owner/repo/sub/dir` — git over HTTPS
- a full URL — `https://…`, `git@host:…`, `file://…`, including repository
  `/tree/<ref>/<path>` URLs
- a local path — absolute, `./`, `../` or `~/`; a relative path resolves from the
  directory of the configuration file that declares the group, so a committed
  `skillsets.toml` describes itself wherever the command runs
- a table for options: `{ path = "…", ref = "…", optional = true }`

If the path itself contains a `SKILL.md`, it is one skill; otherwise the directory is a
container scanned up to three levels deep, and the shallowest `SKILL.md` shadows deeper
ones — the same convention as `npx skills add`. A source marked `optional = true` is
skipped (with a warning) when it cannot be found or synced; every other source is
strict.

## Configuration discovery

The file layout is [config-hierarchy](https://github.com/jr2804/config-hierarchy)'s
[mise-style hierarchy](https://mise.jdx.dev/configuration.html#configuration-hierarchy)
for the application name `skillsets`. The usual files are:

- `skillsets.toml` — shared project configuration, committed
- `skillsets.local.toml` and the hidden `.skillsets.toml` / `.skillsets.local.toml` —
  personal overrides next to it, kept out of git
- `.config/skillsets.toml` — a project configuration kept under `.config/`
- `.config/skillsets/config.toml` + `.config/skillsets/conf.d/*.toml` — the project
  configuration directory
- `~/.config/skillsets/config.toml` + `~/.config/skillsets/conf.d/*.toml` — the user layer

Every file that exists is merged, closest first. Within one level the local variants
(`.config.local.toml`, `config.local.toml`, `.config.toml`) are read first, and
`conf.d/*.toml` files load in reverse alphabetical order, so the alphabetically last
file wins. Parent directories and `/etc/skillsets` are not searched, and
`XDG_CONFIG_HOME` is ignored: the user layer is always `~/.config/skillsets`. The
package documents the full candidate list and knows which file a write belongs in.

`--config` (repeatable) or `SKILLSETS_CONFIG` replaces discovery with the given files
or directories; a directory expands to its `config.toml` and local variants, every
sibling `*.toml`, and `conf.d/*.toml`, with the same reverse-alphabetical ordering.

## Install from a repository

`skillsets-mcp install <owner>/<repo>` adds the skillsets a repository publishes to your
global configuration, so you do not have to write the TOML by hand:

```console
$ uvx skillsets-mcp install jr2804/sdo-skills
installed 3 skillset(s) from jr2804/sdo-skills to /home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml
  3gpp
  etsi
  itut
sync sources: skillsets-mcp sync
serve with: skillsets-mcp serve --skillset 3gpp
paste into your MCP client: {
  "mcpServers": {
    "jr2804-sdo-skills-3gpp": {
      "command": "uvx",
      "args": ["skillsets-mcp", "serve", "--skillset", "3gpp", "--config", "/home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml"]
    }
  }
}
```

The fragment carries one entry per installed skillset (`…-etsi`, `…-itut`), so the
output above is abridged; with a single declared skillset the `--skillset` argument is
omitted, because there is nothing to choose. `sync sources:` appears because the freshly
written file pins git sources that have not been fetched yet — it is a hint, not an
error. Both hints describe the file that was written rather than the checkout it came
from, and the fragment always spells out `--config`, because the client's working
directory and home are not ours.

The repository declares its layout the same way this project documents it: a
`skillsets.toml`, a `skillsets/` directory, or a `.config/skillsets/` tree - or points at
those from `[tool.skillsets] configs` in `pyproject.toml`. Every match of the winning
pattern is read, and all of them merge into one pool, so a `skillsets/` directory is a
catalogue of files rather than a list of independent documents: give each file's groups
unique names and each skillset its own `[skillsets.<name>]` table. Group and skillset
names are configuration identity, and one installer run installs one merged view.
Machine-local variants (`name.local.toml`, `.name.toml`, `.name.local.toml`) and a
`configs` entry that leaves the repository are refused, because neither belongs to what
the repository publishes.

The argument is a `owner/repo` shorthand or a full URL, and a local directory also works
when it is a git checkout, so a repository can be installed before it is pushed. A
`file://` URL is refused: its identity would read as `file`/`tmp`/..., so every source
inside it would be pinned as a `owner/repo` locator for a repository that does not exist.
Pass the directory instead, and its local sources stay local paths.

The installed file is self-contained: every group is renamed `<owner>-<repo>-<group>`,
git sources are pinned (commit by default; `--pin tag` or `--pin none` instead), local
sources inside the repository become pinned repository sources, and sources outside it
are refused. The commit is the default rather than the tag issue #1 proposed: a tag can
be moved or re-pointed, so re-running `install` would silently change what the
repository serves, while a commit id keeps the installed file stable. Files the tool
did not write are never overwritten without `--force`, and an unchanged repository is not
rewritten: re-installing it reports `unchanged` and leaves the file byte-identical.
`--skillset` installs a subset, and `--to`
names the exact file to write (default `~/.config/skillsets/conf.d/<owner>-<repo>.toml`).
Installing every declared skillset is the default, so there is no `--all` flag.

Re-installing a repository whose checkout moved — new commits, a different branch, or a
fresh clone — does not report `unchanged`: the pins of the tables that install reads are
moved to the checkout it just found, and the run says so. Only those locators are
touched, so tables from another `--skillset` run and any hand edit keep the pins they
carry. That is what keeps `install` usable as the update command rather than requiring
`--force`, which would throw the other tables away.

`--namespace <name>` replaces the `<owner>-<repo>` prefix, which is what keeps two
repositories publishing the same group and skillset names apart:

```console
uvx skillsets-mcp install jr2804/sdo-skills --namespace sdo
installed 3 skillset(s) from jr2804/sdo-skills to /home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml
  sdo-3gpp
  sdo-etsi
  sdo-itut
serve with: skillsets-mcp serve --skillset sdo-3gpp
```

A namespaced install emits `sync sources: skillsets-mcp sync` above the `serve` hint
whenever the pinned sources have not been fetched yet. The fragment keys stay
`<owner>-<repo>-<skillset>` even then, so a namespaced table reads
`jr2804-sdo-skills-sdo-3gpp`: the key names the file and the table, which is what a host
needs to tell two installed repositories apart.

Group and skillset names become `sdo-<group>` and `sdo-<skillset>`, while the pinned
locators still name the repository they really come from. Because an installed file is
append-merged rather than re-rendered, adding `--namespace` to an already installed
repository leaves the unprefixed tables in place and adds a second, prefixed set beside
them; `--force` is what rewrites the file from scratch. An empty namespace, or one
outside letters, digits, `.`, `_` and `-`, is refused rather than sanitised.

That merge never drops a table silently. The marker line names the repository that wrote
the file, so a table the file already carries is skipped only for that same repository;
another repository's `[skillsets."all"]` is refused instead —
`…/one.toml was installed from 'acme/lib', which already declares skillset 'all' —
install with --namespace <name> to keep both, or --force to replace the file` — and a
marked file whose header names no repository (one edited by hand, say) is refused the
same way rather than guessed at. A hand edit that only touches prose survives: a
table's title, description or comment may be rewritten without the next run objecting.
What is not a hand edit is a group that names different `sources` or a different
`groups` list than the repository declares — the file would keep a header pinning a
commit those sources do not come from, so it is refused with
`… already declares group 'base' with different sources` rather than kept. So installing
one repository twice stays idempotent, `--namespace` appends a second, prefixed set
beside the first, and `--force` rewrites the file as just the repository being
installed. Two repositories that both declare a skillset named `all` therefore need
`--namespace` to share one target file.

`--list` shows what would be installed without writing anything, and `--list --json`
prints the same inventory as one JSON document; `--json` without `--list` is an error.

## Host configuration

OpenCode (`opencode.jsonc`) — the tools work in every version; builds with the skills
extension expose the same skills natively when `experimental.mcp_skills` is on:

```jsonc
{
  "mcp": {
    "skillsets-writing": {
      "type": "local",
      "command": ["uvx", "skillsets-mcp",
                  "serve", "--config", "path/to/skillsets.toml",
                  "--skillset", "writing"],
      "enabled": true
    }
  }
}
```

To serve several skillsets side by side, register one server per skillset, each with
its own `--skillset` and, when needed, its own `--config`. Claude Code (`.mcp.json`)
splits the array into `"command": "uvx"` and `"args": […]`, as shown in
[Connect an MCP host](#connect-an-mcp-host). A host that implements the skills extension
sees the skills natively (Claude Code 2.1.332+ in beta); otherwise the two tools carry
the same content, one file at a time.

## Commands

| Command                      | Does                                                       |
| ---------------------------- | ---------------------------------------------------------- |
| `serve`                      | Serve a skillset (`--skillset`) over stdio (default) or `--transport http` |
| `catalog`                    | List a skillset's (`--skillset`) skills, in order |
| `check`                      | Validate every group and every declared skillset |
| `sync`                       | Fetch the git sources and write the lock file              |
| `install`                    | Add the skillsets a repository publishes to your configuration (`--list`, `--json`, `--skillset`, `--namespace`, `--to`, `--pin`, `--ref`, `--force`) |

`check` is the gate to run before serving: it reports missing strict sources, skipped
optional ones, invalid skills, duplicate names, groups that fail, overridden skillsets
and skillsets that resolve to zero skills — and exits 1 when anything is wrong.

Shell completion (after the command is on your `PATH`):

```bash
skillsets-mcp --install-completion
```

## Development

```bash
mise dev        # uv sync -U --dev --all-extras --all-groups
mise test       # uv run pytest (100 % coverage gate)
mise lint       # ruff check --fix --unsafe-fixes
mise typecheck  # ty check src/ tests/   (in neither `mise all` nor CI)
mise spell      # codespell src/ tests/
mise format     # pyreorder + ruff format + ruff import sort
mise all        # test + lint + spell + format + format-md + docs
```

A focused run needs `--no-cov` — the coverage gate fails below 100 % on a partial suite:

```bash
uv run pytest --no-cov tests/test_catalog.py
```

Pre-commit hooks:

```bash
pre-commit install
pre-commit run --all-files
```

Documentation (Zensical):

```bash
mise docs                # build the docs (uv run --link-mode=copy zensical build)
uv run zensical serve    # live preview
```

## Project Structure

```text
skillsets-mcp/
├── .config/mise/               # mise task definitions
├── .github/workflows/          # CI + release workflows
├── .agents/                    # DOX state files (onboarding, policies, history)
├── docs/                       # Zensical documentation
├── examples/                   # reference configurations (basic, composed)
├── src/skillsets_mcp/
│   ├── __about__.py            # version metadata
│   ├── config.py               # groups + skillset interpretation
│   ├── sources.py              # source syntax -> local/git sources
│   ├── cache.py                # cache layout and skills.lock.toml
│   ├── git.py                  # dulwich clone/fetch (no git executable)
│   ├── sync.py                 # clone or update the cache checkouts
│   ├── catalog.py              # discovery, shadowing, skill resolution
│   ├── server.py               # FastMCP server, extension + tools
│   └── cli/                    # Cyclopts CLI (app, args, commands)
├── tests/                      # Test suite
├── .copier-answers.yml         # Template version tracking
├── pyproject.toml              # uv + hatch + pytest config
├── ruff.toml                   # Linter + formatter config
├── ty.toml                     # Type checker config
└── README.md
```

The external [`config-hierarchy`](https://pypi.org/project/config-hierarchy/) package
owns the generic mechanics — discovering the mise-style hierarchy, expanding
`--config` paths, merging tables and reporting duplicates/overrides. It has no FastMCP
or `skillsets_mcp` imports and is published on its own;
`src/skillsets_mcp/config.py` only interprets `[groups]` and `[skillset]`.

## Tech Stack

| Layer | Tool | Purpose |
|-------|------|---------|
| Package manager | [uv](https://docs.astral.sh/uv/) | Fast installs, deterministic lockfile |
| Task runner | [mise](https://mise.jdx.dev/) | DAG-based tasks, tool version management |
| Linter + formatter | [ruff](https://docs.astral.sh/ruff/) | Single-binary code quality |
| Type checker | [ty](https://github.com/google/ty) | Strict type checking |
| Testing | [pytest](https://pytest.org/) | Test framework with 100% coverage gate |
| CLI | [Cyclopts](https://cyclopts.readthedocs.io/) | Type-driven CLI parsing and shell completion |
| Server | [FastMCP](https://gofastmcp.com/) | MCP server with the skills extension |
| Spell check | [codespell](https://github.com/codespell-project/codespell) | Code and doc spell checking |
| Documentation | [Zensical](https://github.com/zensical/zensical) | MkDocs Material with executable examples |
| Versioning | [uv-dynamic-versioning](https://github.com/ninoseki/uv-dynamic-versioning) | Git tag-based calendar versioning |
| Hooks | [pre-commit](https://pre-commit.com/) | Automated quality gate |
| CI/CD | GitHub Actions | Test matrix + calendar-version release |

## CI/CD

GitHub Actions runs on every push and PR, with macOS on a nightly schedule:

The test matrix runs with `fail-fast: false`, so a failure on one platform never
cancels the other cells: every job reports its own result rather than "cancelled".

**macOS is not part of the per-push gate.** `macos-latest` is GitHub's arm64 pool, and
it regularly fails to hand out a runner: the job queues for about fifteen minutes and
is then cancelled with `steps: []` — it never ran a single command. That cancelled job
fails the whole run, so every push risked a red `ci` and an alert mail for an
infrastructure hiccup no commit caused. macOS now runs in `macos.yml` at 04:17 UTC
daily (and on demand), where a starved run is one nightly red mark instead of a broken
gate. A failure there is real and worth acting on: the job did have a runner.

| Workflow | Triggers | Jobs |
|----------|----------|------|
| **CI** (`ci.yml`) | push, PR to main | quality (ruff, codespell) + test matrix (3.14, 3.15-dev on Linux/Windows; `fail-fast: false`) + docs build |
| **macOS** (`macos.yml`) | nightly 04:17 UTC, manual | test matrix (3.14, 3.15-dev) on `macos-latest` |
| **Docs** (`docs.yml`) | push to main (docs, README, `zensical.toml`) | builds the Zensical site and deploys it to <https://jr2804.github.io/skillsets-mcp/> |
| **Release** (`release.yml`) | push to main | computes the next calendar version (`YYYY.MM.N`), tags the commit, builds the package, and publishes a GitHub release with the artifacts and notes written from the commit log by `openrouter/free` (OpenRouter) |

Put `[skip release]` in the last commit message to suppress the release path: no tag is
cut and no GitHub release is published.

The release notes use the `OPENROUTER_API_KEY` repository secret (or the `pypi`
environment secret). Without it — or when the request fails — the workflow falls back
to a plain commit list. Set `RELEASE_NOTES_MODEL` to override `openrouter/free`.

## License

MIT — see [LICENSE](LICENSE) for details.

---

Generated from [copier-uv-plus](https://codeberg.org/jr2804/copier-uv-plus).
