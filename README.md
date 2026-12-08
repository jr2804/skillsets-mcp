# Skillsets MCP

Serve named sets of agent skills (**skillsets**) over the
[Model Context Protocol](https://modelcontextprotocol.io), so an MCP host can read them
without copying them into every project.

<!-- markdownlint-disable MD033 -->
<p align="center">
  <a href="#"><img alt="Python 3.14+" src="https://img.shields.io/badge/python-3.14%2B-3776ab?logo=python"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <a href="https://github.com/jr2804/skillsets-mcp/actions"><img alt="CI" src="https://github.com/jr2804/skillsets-mcp/actions/workflows/ci.yml/badge.svg"></a>
</p>
<!-- markdownlint-enable MD033 -->

A configuration file declares **groups** — named collections of git or local skill
sources, which may in turn reference other groups — and a **skillset** that selects the
groups one server exposes. The server exposes the skills through the MCP Skills
extension (`skills/list`, `skills/get`, `skill://<name>/SKILL.md` resources) and, for
hosts that do not speak that extension yet, through two plain tools: `list_skills` and
`read_skill`.

Skill content is not in this repository. Any agent-skills repository works: point a
group at it with a git source (`owner/repo/sub/dir`) or a local path. The examples use
fictional repositories only.

## Concepts

- **Group** — a named collection of skills. It lists local or git `sources`, other
  groups, or both; a composed group resolves to the referenced groups followed by its
  own sources. Groups from every configuration file join one pool, so a later file can
  extend a group with `groups = ["base"]`.
- **Skillset** — one entity a server loads: a named selection of groups
  (`groups = [...]`, or every group when omitted). Several skillsets may be declared as
  `[skillsets.<name>]` tables, the closest definition of a name winning; one MCP process
  serves exactly one of them, picked with `--skillset` when more than one is declared.
- A group referenced twice in one list, defined twice, unknown, or part of a cycle is
  an error. A diamond (`a` and `b` both reference `base`) is fine: each group expands
  once.

---

## Quick Start

```bash
# Clone and set up
git clone https://github.com/jr2804/skillsets-mcp.git
cd skillsets-mcp
mise dev
```

## Configure

Configuration is TOML. Groups and the skillset may live in one file:

```toml
[groups.local]
sources = ["./skills"]

[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[groups.writing]
groups = ["shared"]
sources = ["acme/skill-library/skills/writing"]

[skillset]
name = "writing"
title = "Writing"
description = "Shared plus writing skills."
groups = ["local", "writing"]
```

A group may list `sources`, `groups`, or both. The composed `writing` group expands to
`shared` first, then its own source.

The example keeps the single `[skillset]`. To declare more than one, use named tables;
`serve` and `catalog` then take `--skillset <name>`, and `check` resolves all of them:

```toml
[skillsets.writing]
groups = ["local", "writing"]

[skillsets.minimal]
groups = ["local"]
```

A source is one of:

- `owner/repo`, optionally `owner/repo@ref` and `owner/repo/sub/dir` — git over HTTPS
- a full URL — `https://…`, `git@host:…`, `file://…`, including repository `/tree/<ref>/<path>` URLs
- a local path — absolute, `./`, `../` or `~/`; relative paths resolve from the
  working directory, so run the commands from the project root
- a table for options: `{ path = "…", ref = "…", optional = true }`

If the path itself contains a `SKILL.md`, it is one skill; otherwise the directory is a
container scanned up to three levels deep, and the shallowest `SKILL.md` shadows deeper
ones — the same convention as `npx skills add`. A skill name must be unique across the
expanded groups: a duplicate is an error naming both sources. A source marked
`optional = true` is skipped (with a warning) when it cannot be found or synced; every
other source is strict.

### Configuration hierarchy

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

Groups from every file join one pool; defining the same group twice is an error. When
several files define `[skillset]`, the closest one wins and `check` lists the
overridden ones. `groups` may be omitted, in which case the skillset uses every group;
`name` defaults to the file stem, `title` to the name.

`--config` (repeatable) or `SKILLSETS_CONFIG` replaces discovery with the given files
or directories; a directory expands to its `config.toml` and local variants, every
sibling `*.toml`, and `conf.d/*.toml`, with the same reverse-alphabetical ordering.

## Sync, then serve

Git sources are cloned on demand through [dulwich](https://www.dulwich.io/), never
on startup — no git executable is required:

```bash
uvx skillsets-mcp sync
uvx skillsets-mcp serve
```

`sync` materialises one shallow checkout per repository (and ref) under the cache — `--cache`, `SKILLSETS_CACHE`, or `~/.cache/skillsets` — and records the
resolved commits in `skills.lock.toml` beside it. `serve`, `catalog` and `check` only
read that cache, so they are safe to run offline; an unsynced repository makes them
fail with an instruction to run `sync`. Local sources need no sync at all.

`examples/basic.toml` shows local, git and a composed group; `examples/composed.toml`
shows a group built from another group. Their git sources are fictional, so replace
them with repositories you can reach before running `sync`.

## Install from a repository

`skillsets-mcp install <owner>/<repo>` adds the skillsets a repository publishes to your
global configuration, so you do not have to write the TOML by hand:

```console
$ uvx skillsets-mcp install jr2804/sdo-skills
installed 3 skillset(s) from jr2804/sdo-skills to /home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml
  - 3gpp — 3GPP Writer
  - etsi — ETSI Writer
  - itut — ITU-T Writer
serve with: skillsets-mcp serve --skillset 3gpp
```

The repository declares its layout the same way this project documents it: a
`skillsets.toml`, a `skillsets/` directory, or a `.config/skillsets/` tree - or points at
those from `[tool.skillsets] configs` in `pyproject.toml`. `--list` shows what would be
installed without writing anything.

The installed file is self-contained: every group is renamed `<owner>-<repo>-<group>`,
git sources are pinned (commit by default; `--pin tag` or `--pin none` instead), local
sources inside the repository become pinned repository sources, and sources outside it
are refused. Files the tool did not write are never overwritten without `--force`, and
an unchanged repository is not rewritten. `--skillset` installs a subset, and `--to`
names the exact file to write (default `~/.config/skillsets/conf.d/<owner>-<repo>.toml`).

## Host configuration

OpenCode (`opencode.jsonc`) — the tools work in every version; builds with the skills
extension expose the same skills natively when `experimental.mcp_skills` is on:

```jsonc
{
  "mcp": {
    "skillsets-writing": {
      "type": "local",
      "command": ["uvx", "skillsets-mcp",
                  "serve", "--config", "path/to/basic.toml"],
      "enabled": true
    }
  }
}
```

To serve several skillsets side by side, register one server per skillset, each with
its own `--config`. Claude Code (`.mcp.json`) takes the same `command` array under
`mcpServers`. A host that implements the skills extension sees the skills natively
(Claude Code 2.1.332+ in beta); otherwise the two tools carry the same content, one
file at a time.

## Commands

| Command                      | Does                                                       |
| ---------------------------- | ---------------------------------------------------------- |
| `serve`                      | Serve a skillset (`--skillset`) over stdio (default) or `--transport http` |
| `catalog`                    | List a skillset's (`--skillset`) skills, in order |
| `check`                      | Validate every group and every declared skillset |
| `sync`                       | Fetch the git sources and write the lock file              |
| `install`                    | Add the skillsets a repository publishes to your configuration (`--list`, `--skillset`, `--to`, `--pin`, `--ref`, `--force`) |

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

GitHub Actions runs on every push and PR:

| Workflow | Triggers | Jobs |
|----------|----------|------|
| **CI** (`ci.yml`) | push, PR to main | quality (ruff, codespell) + test matrix (3.14, 3.15-dev on Linux/macOS/Windows) + docs build |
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
