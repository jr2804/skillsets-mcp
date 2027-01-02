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

A **skillset** is a named set of skill sources, and it may include other skillsets to
reuse what they collect. `skillsets-mcp serve` offers one skillset over MCP, so a host
reads the skills where they already live: nothing is copied into the project, and a
fix lands once in the repository that owns the skill instead of in every copy. Hosts
that implement the MCP Skills extension (`skills/list`, `skills/get`,
`skill://<name>/SKILL.md` resources) see the skills natively; every other host calls
`list_skills()` for the catalogue and `read_skill(name, path="SKILL.md")` for one file.

Skill content is not in this repository. **This is not a skills library** — any
agent-skills repository works, as a git source (`gh:owner/repo/sub/dir` or a full URL)
or a local path. The tutorial uses fictional repositories; the `jr2804/sdo-skills`
reference below is real. An unprefixed path is local.

Most of the agent-skills ecosystem solves the *installation* side: it copies or
symlinks skills into the directories each agent reads, or pins them beside the tools
that ship them. `skillsets-mcp` is the delivery side — it reads skills from wherever
they live and serves a chosen set over MCP, so one repository can feed several
projects, hosts and named selections without copying a single file. [Related
projects](#related-projects) lists those tools and what each does that this one
does not.

## Connect an MCP host

[`jr2804/sdo-skills`](https://github.com/jr2804/sdo-skills) publishes three ready-made
skillsets in its `skillsets/` directory. A shared `common` skillset is declared once,
and `etsi.toml`, `3gpp.toml` and `itut.toml` each declare one writer skillset that
includes it:

```toml
# two of the files in sdo-skills/skillsets/: the shared one, and 3gpp.toml
[skillsets.common]
sources = ["gh:jr2804/sdo-skills/common"]

[skillsets.3gpp]
title = "3GPP Writer"
description = "The 3GPP writing skills of jr2804/sdo-skills."
include = ["common"]
sources = ["gh:jr2804/sdo-skills/3gpp"]
```

Point a host at that directory and the merge is visible to it. The first `serve` (or
`catalog`) clones every git source the served skillset needs into `~/.cache/skillsets`,
so no manual `sync` is needed beforehand; later runs read those checkouts without
fetching. `sync` is the explicit fetch: it updates the checkouts, materialises remote
declarations and records the resolved commits and a SHA-256 content digest of each
checkout in `skills.lock.toml`:

```console
$ uvx skillsets-mcp sync --config ~/src/sdo-skills/skillsets
synced gh:jr2804/sdo-skills/itut at b04e350395f8
synced gh:jr2804/sdo-skills/common at b04e350395f8
synced gh:jr2804/sdo-skills/etsi at b04e350395f8
synced gh:jr2804/sdo-skills/3gpp at b04e350395f8
synced https://forge.etsi.org/rep/reimes/etsi-portal-tool at 4c9d6e05c043
lock: /home/me/.cache/skillsets/skills.lock.toml
```

`--skillset` is required here because the directory declares three skillsets that
nothing else includes; `common` can still be served on its own. Each skillset is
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
of `common` and the eight `3gpp-*` ones. The `etsi-tools` skillset holds one optional
source; had it been unreachable, `sync` would have printed `skipped optional …` and
carried on instead of failing. `sync` records every commit and content digest in
`skills.lock.toml`; after that, `serve`, `catalog` and `check` read the cached
checkouts without fetching and verify that each checkout still matches its lock entry:

```console
$ uvx skillsets-mcp catalog --config ~/src/sdo-skills/skillsets --skillset 3gpp
skillset 3gpp — 13 skills
  sdo-docx                         Formatting conventions and safe editing operations for .docx deliverables in standards work. Use
  sdo-drafting                     Deliverable drafting for ETSI, 3GPP and ITU-T standards documents: skeleton and template selecti
  [… 11 more, one line per skill …]
```

`check` never fetches, so on a cold cache it reports
`error: source 'gh:jr2804/sdo-skills/common' is not synced — run skillsets-mcp sync`;
`serve` and `catalog` clone the missing checkout instead.

## Contents

- [What problem does this solve?](#what-problem-does-this-solve)
- [Connect an MCP host](#connect-an-mcp-host)
- [Why skillsets?](#why-skillsets)
- [Related projects](#related-projects)
- [Tutorial](#tutorial)
  - [1. Serve a single skill](#1-serve-a-single-skill)
  - [2. Collect skills into a skillset](#2-collect-skills-into-a-skillset)
  - [3. Compose skillsets](#3-compose-skillsets)
  - [4. Declare several skillsets](#4-declare-several-skillsets)
  - [5. Split the configuration across files](#5-split-the-configuration-across-files)
  - [6. Clone on first use, sync to update](#6-clone-on-first-use-sync-to-update)
  - [Source syntax](#source-syntax)
  - [Inspect a source](#inspect-a-source)
- [Configuration discovery](#configuration-discovery)
- [Security and trust](#security-and-trust)
- [Where a repository declares its skillsets](#where-a-repository-declares-its-skillsets)
- [Install from a repository](#install-from-a-repository)
- [Host configuration](#host-configuration)
- [Manage skillsets](#manage-skillsets)
- [Commands](#commands)
- [Development](#development)
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [CI/CD](#cicd)
- [License](#license)

## Why skillsets?

Copying a skill into each project — or letting a tool compile it into each agent's
files — works for one host in one repository, but not for several projects, tools
and hosts ([the problem above](#what-problem-does-this-solve)). A skillset
configuration keeps the skill in its own repository and serves the set a host asks
for:

- **One source of truth.** Skills stay in their own repositories. Every project points
  at the same source, so an update lands everywhere instead of drifting between copies.
- **Enable sets, not a pile of files.** A skillset selects the skills a server exposes;
  unused skills stay out of the context without being deleted or moved.
- **Composition instead of duplication.** A shared skillset is defined once and included
  by every skillset that needs it. Skillsets can include other skillsets, and each one
  expands exactly once even when several paths reach it.
- **Subfolders are first-class.** A source may be one skill directory, a repository
  subdirectory, or a whole tree. Containers are scanned up to three levels and the
  shallowest `SKILL.md` wins — no flattening, symlinking or renaming.
- **Per-project overrides without forks.** Commit `skillsets.toml` for the team and put
  personal additions in `skillsets.local.toml`, which stays out of git.
- **Reproducible and offline-friendly.** Git sources are pinned by commit and
  content digest in `skills.lock.toml`; `sync` is the only command that fetches, and
  `serve`, `catalog` and `check` verify the local cache against the lock without
  fetching. `--locked` refuses anything unlocked; `sync --frozen` checks out the
  locked commits without moving them.
- **Host-agnostic, nothing to install into a project.** One MCP server per skillset
  works with any MCP host; hosts that implement the skills extension see the skills
  natively, the rest use the two tools. Unless you opt into `link`, no copies, symlinks
  or per-agent outputs are written into the project. The same repositories remain normal
  skills repositories — `npx skills add` still works — so you do not have to choose
  between the two worlds.

## Related projects

Several projects manage agent skills and agent configuration. They mostly solve the
other half — materialising skills into directories or files an agent reads — and
complement `skillsets-mcp`: none of them serves a composable, named skill catalogue over
MCP.

| Project | What it does | How it differs from `skillsets-mcp` |
| --- | --- | --- |
| [hidsp/dot-agents](https://github.com/hidsp/dot-agents) | One `.agents/` source of truth for rules, skills and MCP settings, compiled into 12 agent targets; remote packs with a lock file, profiles, drift checks and a GitHub Action | Generates agent-specific files (rules and MCP configs too) and installs packs into the repository; no MCP skills server, named skillsets or include composition |
| [getsentry/dotagents](https://github.com/getsentry/dotagents) | Declares skills, MCP servers, hooks, subagents and plugins in `agents.toml`; symlinks skills into about 10 agent directories; lock file, trust policy, `--all` discovery | Also owns MCP server, hook, subagent and plugin configuration; global or project scope rather than merged layers; no MCP skills server, named skillsets or include composition |
| [mise `skills`](https://mise.jdx.dev/cli/skills.html) | Tool manager; tools ship skills matching the active version, and experimental `[skills]` declares git, npm or local skills; lock file with digest, file excludes, patches and frontmatter overrides; symlinks into agent directories | Ties skills to tool versions and symlinks them into the project; no MCP skills server, named skillsets, include graph or remote declarations |

What `skillsets-mcp` does that they do not:

- **MCP delivery, not copies.** One MCP server per skillset works in any MCP host; hosts
  with the skills extension read the catalogue natively, the rest call two tools.
  Nothing is written into the project unless you opt into `link`, which exports one
  skillset into an agent's native directory under an ownership manifest.
- **Named, composable skillsets.** The `include` graph with deterministic order,
  diamonds, closest-wins shadowing across layers and duplicate-name errors. A host is
  pointed at one skillset rather than a flat pile of skills.
- **Layered, recursive declarations.** Project and user layers, `conf.d` splitting,
  remote `kind = "skillsets"` declarations, custom backends, and `install` to pin a
  published repository's skillsets under a namespace.
- **Management that stays live.** The same seven manage operations work through the
  CLI, the Python API and MCP tools; a running server validates and reloads in place;
  `validate` and `check` run offline for CI.

They can be used together: for example mise installs tools and tasks while
`skillsets-mcp` serves the shared skillsets a team composes from several repositories.

## Tutorial

The steps build on each other. Each shows the configuration and the command to try it.

### 1. Serve a single skill

A **skillset** lists **sources**. The smallest useful configuration is one skillset
pointed at a directory that contains a single `SKILL.md`:

```text
my-project/
├── skillsets.toml
└── skills/
    └── release-notes/
        └── SKILL.md
```

```toml
# skillsets.toml
[skillsets.release-notes]
sources = ["./skills/release-notes"]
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

### 2. Collect skills into a skillset

A skillset is the unit you enable or disable. Add more sources to it:

```toml
[skillsets.writing]
sources = [
  "./skills/release-notes",
  "./skills/changelog",
  "gh:acme/skill-library/editorial",
]
```

Sources keep their order, so skills are served in the order the skillset lists them.

### 3. Compose skillsets

A skillset may include other skillsets as well as list sources:

```toml
[skillsets.shared]
sources = ["gh:acme/skill-library/shared"]

[skillsets.writing]
include = ["shared"]
sources = ["./skills/release-notes", "./skills/changelog"]
```

Resolution is deterministic:

1. Included skillsets come first, in the order they are listed, then the skillset's own
   sources.
2. Every skillset expands once. A diamond (`a` and `b` both include `base`) is fine.
3. Including the same skillset twice in one list, including an unknown skillset, or a
   cycle (`a` → `b` → `a`) is an error.
4. Skill names must be unique across the expanded skillsets. A duplicate is an error
   that names both sources — silence would hide a collision between two repositories.

### 4. Declare several skillsets

Add more `[skillsets.<name>]` tables. Each one is a complete selection and can be
served on its own:

```toml
[skillsets.writing]
title = "Writing"
description = "Shared skills plus the writing sources."
include = ["shared"]
sources = ["./skills/release-notes", "./skills/changelog"]

[skillsets.minimal]
title = "Minimal"
include = ["shared"]
```

One MCP process serves exactly one skillset:

```console
$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio

$ skillsets-mcp catalog --skillset minimal
skillset minimal — 2 skills
```

When exactly one skillset is not included by another, the flag is optional. When
several can be served, `serve` and `catalog` ask for `--skillset`; `check` resolves
all of them. Use `--skillset` as soon as there is a choice — it makes the server's
contents explicit in the host configuration. A skillset that others include is still
a skillset in its own right: `--skillset shared` serves just the shared skills.

### 5. Split the configuration across files

Skillsets do not have to live in one file. A project can use a
`.config/skillsets/conf.d/` tree, the same way mise does:

```text
my-project/
└── .config/
    └── skillsets/
        ├── config.toml
        └── conf.d/
            ├── 10-shared.toml
            ├── 20-writing.toml
            └── 30-minimal.toml
```

```toml
# .config/skillsets/conf.d/10-shared.toml — defined once, included everywhere
[skillsets.shared]
sources = ["gh:acme/skill-library/shared"]
```

```toml
# .config/skillsets/conf.d/20-writing.toml
[skillsets.writing]
title = "Writing"
include = ["shared"]
sources = ["gh:acme/skill-library/writing"]
```

```toml
# .config/skillsets/conf.d/30-minimal.toml
[skillsets.minimal]
title = "Minimal"
include = ["shared"]
```

Every file is merged into one configuration: **`[skillsets.<name>]`** may appear in
several files, and the definition closest to the project wins — `check` reports the
overridden ones.

The same mechanism gives you personal overrides: keep the shared `skillsets.toml` in
git and add `skillsets.local.toml` with extra skillsets or a closer definition of one.

### 6. Clone on first use, sync to update

Git sources are fetched explicitly:

```console
$ skillsets-mcp sync
synced gh:acme/skill-library/shared at 3f2c1ab9d7e4
lock: /home/me/.cache/skillsets/skills.lock.toml

$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio
```

`sync` writes one shallow checkout per repository and ref under
`~/.cache/skillsets` (`--cache` or `SKILLSETS_CACHE` override it) and records each
resolved commit plus a deterministic `sha256:` digest of the checkout's files
(excluding `.git`) in `skills.lock.toml`. `serve`, `catalog` and `check` verify that
the cached checkout is at the locked commit and still has that digest; a modified
cache or a moved pin fails with a message to run `sync`. A missing checkout is cloned
at its locked commit when `serve` or `catalog` bootstraps. When the lock file is
absent they simply use the cache as before, so a laptop can start the server without
network access.

For CI and reproducible checkouts:

- `--lock PATH` (or `SKILLSETS_LOCK`) selects an explicit lock file instead of
  `<cache>/skills.lock.toml`; `sync --lock PATH` writes there, so a lock can be
  committed or passed as a build artifact. No project lock is auto-discovered.
- `--locked` (or `SKILLSETS_LOCKED=1`) on `serve`, `catalog`, `check` and `sync`
  requires every strict git source to have a matching lock entry and refuses to clone
  a missing checkout; optional sources may still be skipped.
- `sync --frozen` fetches no branch tips: it checks out the commit already recorded in
  the lock (cloning the repository when needed), verifies its digest, and fails on a
  missing entry or modified cache. Use it for offline or reproducible runs.

All lock-aware commands accept `--lock` and `--locked`; `sync --frozen` implies strict
verification.

### Source syntax

A source is one of:

- a local path — absolute, `./`, `../` or `~/`; an unprefixed path is always local
  (there is no implicit `owner/repo` shorthand), and a relative path resolves from
  the directory of the configuration file that declares the skillset, so a committed
  `skillsets.toml` describes itself wherever the command runs
- a backend-qualified repository — `gh:owner/repo`, `cb:owner/repo`, `gl:group/…`,
  optionally with `@ref` and a subdirectory. `gh` and `cb` know a repository is two
  segments; `gl` namespaces nest, so everything after `gl:` is the repository path
  unless `//` separates the repository from a subdirectory
- a full URL — `https://…`, `git@host:…`, `file://…`, including repository
  `/tree/<ref>/<path>` URLs
- a table for options: `{ path = "…", ref = "…", optional = true, kind = "skills",
  select = "…", exclude = […], omit = […], frontmatter = { … },
  frontmatter_remove = […], patches = […] }`. `kind = "skillsets"` reads the source as
  a remote skillsets declaration and resolves the skillsets it includes recursively;
  `select` and `exclude` take glob patterns or `re:` regular expressions, and a source
  whose patterns match nothing is an error unless it is optional. A source pinned
  through the table's `ref` is named `path@ref` by `sync`, `catalog`, `check` and
  `skills.lock.toml`

Repository sources resolve a subdirectory below the conventional root for their kind
— `skills/` for skills, `skillsets/` for skillsets — and fall back to the repository
root when that directory does not exist. Write `//` before the path to force the
repository root; an explicit `skills/` or `skillsets/` prefix is accepted as well.
Add a host with a `[backends.<name>]` table: `url = "https://host/{repo}.git"`, and
optionally `repo_segments = 2` to name how many leading path segments form the
repository (when omitted, the whole path is the repository). Built-in backends cannot
be overridden.

`ref` pins a git source only. A local path that names one — `{ path = "./skills",
ref = "v1" }` or `./skills@v1` — is an error, because nothing would honour the pin.

Shaping options adjust a source's skills without touching its files. `omit` drops
files matching a glob relative to each skill directory (`references/**`, `**/*.tmp`);
a pattern may not match `SKILL.md`, and a pattern matching nothing is an error.
`frontmatter` overrides keys in each skill's YAML frontmatter (nested tables merge,
scalars and lists replace), `frontmatter_remove` deletes keys, and `patches` lists
unified diff files resolved relative to the configuration file that declared the
skillset. Shaping copies each skill into `derived/` under the cache, keyed by its
content and options; checkouts and local sources are never modified, and `sync`
clears the derived cache. `install` cannot carry patch files and refuses a source
that uses `patches` — declare such sources in a local configuration instead. The
manage CLI verbs and MCP tools accept the same options.

If the path itself contains a `SKILL.md`, it is one skill; otherwise the directory is a
container scanned up to three levels deep, and the shallowest `SKILL.md` shadows deeper
ones — the same convention as `npx skills add`. A source marked `optional = true` is
skipped (with a warning) when it cannot be found, synced, or matched; every other
source is strict.

### Inspect a source

`skillsets-mcp discover` shows what a source or repository offers without declaring it first:

```bash
skillsets-mcp discover gh:acme/skill-library
skillsets-mcp discover gh:acme/skill-library --all --json
skillsets-mcp discover gh:acme/skill-library --kind skillsets
```

The default view scans the conventional `skills/` root; `--all` searches the whole checkout for skill
directories, skipping dot directories and skills nested inside another skill, and refuses duplicate
directory names with both paths. `--ref`, `--select`, `--exclude`, `--optional`, `--offline` and
`--trusted-only` behave as for declared sources, and `--json` prints one document with the same
fields. Discovering needs no configuration unless custom backends are involved, in which case normal
discovery or `--config` supplies them; a cold-cache git source is cloned unless `--offline` or locked
mode is active.

## Configuration discovery

The file layout is [config-hierarchy](https://github.com/jr2804/config-hierarchy)'s
[mise-style hierarchy](https://mise.jdx.dev/configuration.html#configuration-hierarchy)
for the application name `skillsets`. The usual files are:

- `skillsets.toml` — shared project configuration, committed
- `skillsets.local.toml` and the hidden `.skillsets.toml` / `.skillsets.local.toml` —
  personal overrides next to it, kept out of git
- `skillsets/*.toml` — a project's own directory of skillsets, one file each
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

A repository that publishes its skillsets declares them in one of these places —
[which one to pick is settled here](#where-a-repository-declares-its-skillsets) —
and the same files answer for `install` and for plain discovery, so a repository
is read as one configuration of itself.

`--config` (repeatable) or `SKILLSETS_CONFIG` replaces discovery with the given files,
directories, or remote declaration sources (`gh:owner/repo`, a full URL). A directory
expands to its `config.toml` and local variants, every sibling `*.toml`, and
`conf.d/*.toml`, with the same reverse-alphabetical ordering. `sync` materialises
remote declaration sources — and any `kind = "skillsets"` source they reach — into
the cache before reading them; `serve`, `catalog` and `check` read only the cache.

## Security and trust

`skillsets-mcp` does not execute skill content: fetching, syncing, validating,
cataloguing and serving only read files. Git access uses dulwich, never a `git`
executable. Skill content is still instructions for your agent — review a
repository before serving its skills.

Safety limits are enforced on every source regardless of whether it is local, a
git checkout, or a shaped copy:

- A container scan visits at most 1,024 entries and a skill directory contains at
  most 1,024 entries. A skill file may be at most 1 MiB and a skill at most 5 MiB.
- Directory symlinks are not followed during discovery. A symlink inside a skill
  that points outside its source root is refused, and submodule/gitlink entries in
  cached checkouts are rejected.
- On POSIX, cached checkout files are made read-only after a clone or update and
  thawed before the next one. The lock digest from `sync` remains the integrity
  check on every platform.

Which commands can reach the network: `sync` fetches updates and remote
declarations, `install` clones a repository and its optional ref, and `serve` or
`catalog` clone a missing checkout on first use. `validate` and `check` never touch
the network, and `check` reads only the cache. Pass `--offline` (or set
`SKILLSETS_OFFLINE=1`) to `serve`, `catalog`, `check`, `sync`, `install` and the
manage commands to refuse every clone or fetch with a clear "cache is missing"
message; optional remote declarations are skipped with a warning, and locked mode
already refuses to clone a missing checkout.

For an opt-in trust policy, `~/.config/skillsets/trust.toml` lists allowed git
source patterns (matched against the locator or URL) and trusted local path roots.
It is user-layer only — a project configuration can never widen it. Manage it with
`trust-add`, `trust-remove` and `trust-list`. Pass `--trusted-only` (or set
`SKILLSETS_TRUSTED_ONLY=1`) to `serve`, `catalog`, `check`, `sync` and `install` to
refuse sources that do not match the list; local sources must then stay inside the
project/config roots or a trusted path root. Default mode is unchanged so existing
setups keep working.

## Where a repository declares its skillsets

A repository that publishes skillsets declares them once, in one of these places.
They are all read, and where two of them declare the same skillset, the one
higher in this list wins:

| Spelling | For |
| --- | --- |
| `pyproject.toml` → `[tool.skillsets] configs` | naming the files outright; it replaces the spellings below |
| `skillsets/*.toml` | many skillsets, one file each |
| `skillsets.toml` | one or a few skillsets |
| `.config/skillsets.toml` | a project that keeps its configuration under `.config/` |
| `.config/skillsets/config.toml` + `conf.d/*.toml` | the configuration directory |

**The recommendation: `skillsets.toml` for a repository with one or a few
skillsets, `skillsets/` for many.** A template can only scaffold one default,
and `skillsets.toml` is it: the smallest thing that works, in a file every
surface already knows.

`skillsets/` is one document split across files, not several documents: every
`[skillsets.<name>]` table declared in any of them is declared once, and a name
two files declare counts once — the closer file wins, and `check` reports the one
it shadowed. So a repository that keeps both spellings is read as one
configuration, and `install` publishes the same skillsets `catalog` lists inside
the repository. The user's own layer (`~/.config/skillsets/`) sits below the
project's declaration and applies on top of it.

`[tool.skillsets] configs` is the explicit override: it names the files, and
those files are the whole declaration. It must name files inside the repository
— not directories, not a path that leaves it — and never a machine-local
variant.

A relative source resolves against the directory of the file that declares it:
`skillsets/all.toml` says `../skills`, a root `skillsets.toml` says `./skills`.

The machine-local variants — `name.local.toml`, `.name.toml`,
`.name.local.toml` — are one machine's edits. Plain discovery reads them;
`install` refuses to publish them.

## Install from a repository

`skillsets-mcp install gh:<owner>/<repo>` adds the skillsets a repository publishes to
your global configuration, so you do not have to write the TOML by hand:

```console
$ uvx skillsets-mcp install gh:jr2804/sdo-skills
installed 5 skillset(s) from jr2804/sdo-skills to /home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml
  jr2804-sdo-skills-common
  jr2804-sdo-skills-3gpp
  jr2804-sdo-skills-etsi-tools
  jr2804-sdo-skills-etsi
  jr2804-sdo-skills-itut
sync sources: skillsets-mcp sync
serve with: skillsets-mcp serve --skillset jr2804-sdo-skills-3gpp
paste into your MCP client: {
  "mcpServers": {
    "jr2804-sdo-skills-3gpp": {
      "command": "uvx",
      "args": [
        "skillsets-mcp",
        "serve",
        "--skillset",
        "jr2804-sdo-skills-3gpp",
        "--config",
        "/home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml"
      ]
    },
    …
  }
}
```

The file carries one table per declared skillset, building blocks included; the
fragment carries one entry per skillset a server can serve (`…-3gpp`, `…-etsi`,
`…-itut`), so the output above is abridged. With a single such skillset the
`--skillset` argument is omitted, because there is nothing to choose. `sync sources:`
appears because the freshly written file pins git sources that have not been fetched
yet — it is a hint, not an error. Both hints describe the file that was written rather
than the checkout it came from, and the fragment always spells out `--config`, because
the client's working directory and home are not ours.

The repository declares its layout the way
[every repository does](#where-a-repository-declares-its-skillsets): a
`skillsets.toml`, a `skillsets/` directory, a `.config/skillsets/` tree - or the
files named by `[tool.skillsets] configs` in `pyproject.toml`. Every one of
those files is read and they merge into one configuration, so a `skillsets/`
directory is one document split across files: each `[skillsets.<name>]` table
declared anywhere in it is installed, and a name declared in two files counts
once, the closer definition winning. Skillset names are configuration identity,
and one installer run installs one merged view. Machine-local variants
(`name.local.toml`, `.name.toml`, `.name.local.toml`) and a `configs` entry that
leaves the repository are refused, because neither belongs to what the repository
publishes.

Repositories that only hold plain skills and no declaration can be installed with
`--fallback`: `install` searches the clone for skill directories and synthesizes one
skillset named after the repository, written with the usual prefix. Declaring and
publishing skillsets stays the primary path — it controls names, titles,
descriptions and composition.

The argument is a backend-qualified repository (`gh:owner/repo`, `gl:group/repo`, a
custom backend) or a full URL, and a local directory also works when it is a git
checkout, so a repository can be installed before it is pushed. A `file://` URL is
refused: its identity would read as `file`/`tmp`/..., so its sources could not be
pinned to a repository that exists. Pass the directory instead, and its local sources
stay local paths.

The installed file is self-contained: every skillset is renamed
`<owner>-<repo>-<skillset>`, and every name in an `include` list follows; git sources
are pinned (commit by default; `--pin tag` or `--pin none` instead), local sources
inside the repository become pinned repository sources, and sources outside it are
refused. The commit is the default rather than the tag issue #1 proposed: a tag can
be moved or re-pointed, so re-running `install` would silently change what the
repository serves, while a commit id keeps the installed file stable. Files the tool
did not write are never overwritten without `--force`, and an unchanged repository is not
rewritten: re-installing it reports `unchanged` and leaves the file byte-identical.
`--skillset` installs one skillset together with the skillsets it includes, and `--to`
names the exact file to write (default `~/.config/skillsets/conf.d/<owner>-<repo>.toml`).
Installing every declared skillset is the default, so there is no `--all` flag.

Re-installing a repository whose checkout moved — new commits, a different branch, or a
fresh clone — does not report `unchanged`: the pins of the tables that install reads are
moved to the checkout it just found, and the run says so. Only those locators are
touched, so tables from another `--skillset` run and any hand edit keep the pins they
carry. That is what keeps `install` usable as the update command rather than requiring
`--force`, which would throw the other tables away.

`--namespace <name>` replaces the `<owner>-<repo>` prefix with a shorter one:

```console
$ uvx skillsets-mcp install gh:jr2804/sdo-skills --namespace sdo
installed 5 skillset(s) from jr2804/sdo-skills to /home/me/.config/skillsets/conf.d/jr2804-sdo-skills.toml
  sdo-common
  sdo-3gpp
  sdo-etsi-tools
  sdo-etsi
  sdo-itut
sync sources: skillsets-mcp sync
serve with: skillsets-mcp serve --skillset sdo-3gpp
```

A namespaced install emits `sync sources: skillsets-mcp sync` above the `serve` hint
whenever the pinned sources have not been fetched yet. Every skillset name becomes
`sdo-<skillset>` and every `include` entry follows, while the pinned locators still
name the repository they really come from. Because an installed file is append-merged
rather than re-rendered, adding `--namespace` to an already installed repository leaves
the first set of tables in place and adds a second, namespaced set beside them;
`--force` is what rewrites the file from scratch. An empty namespace, or one outside
letters, digits, `.`, `_` and `-`, is refused rather than sanitised.

That merge never drops a table silently. The marker line names the repository that
wrote the file, and a table the file already carries is skipped only while it still
says what its repository says. A hand edit that only touches prose survives: a
table's title, description or comment may be rewritten without the next run objecting.
What is not a hand edit is a skillset that names different `sources` or a different
`include` list than the repository declares — the file would keep a header pinning a
commit those sources do not come from, so it is refused with `… already declares
skillset 'acme-lib-base' with different sources` rather than kept.

Two repositories can share one target file without colliding, because every written
name carries its repository's prefix: a second `install --to <same file>` appends its
own tables and leaves the first repository's untouched. They meet only under one
`--namespace`, and the second run is then refused instead of guessed at —
`…/one.toml was installed from 'acme/lib', which already declares skillset 'x-all' —
install with --namespace <name> to keep both, or --force to replace the file`. A marked
file whose header names no repository (one edited by hand, say) is refused the same
way whenever it declares a table the install would write. So installing one repository
twice stays idempotent, `--force` rewrites the file as just the repository being
installed, and a file the tool did not write is never touched without it.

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

## Manage skillsets

`create-skillset`, `edit-skillset`, `delete-skillset`, `add-source`, `remove-source`,
`add-include` and `remove-include` maintain the configuration itself. The same seven
operations are MCP tools on the server (`create_skillset`, `edit_skillset`,
`delete_skillset`, `add_source`, `remove_source`, `add_include`, `remove_include`)
and a Python API in `src/skillsets_mcp/manage.py` (`Manager`, bound to a working
directory and home). A running server reloads in place after a tool write and
refuses a write whose reload would break; the refusal names what no longer
resolves.

```bash
skillsets-mcp create-skillset writing --source ./skills/writing --title Writing
skillsets-mcp add-source writing gh:acme/skill-library/skills/shared
skillsets-mcp add-include writing shared
skillsets-mcp edit-skillset writing --description "Shared plus writing skills"
skillsets-mcp remove-include writing extra
skillsets-mcp delete-skillset minimal
```

`add-source <skillset> <repo> --all` searches the whole repository (a local checkout or
a cached git source) and adds one pinned source per skill directory, so each can be
selected independently; without `--all` the given source is added as one container.

Where a write lands is decided the same way everywhere:

- `--scope project` (the default) or `--scope user` (alias `global`) selects the
  project or the user layer.
- `--file <path>` overrides the scope and names the exact file to write.
- Without `--file`, a create goes to the closest file that already declares
  skillsets — a project that declares none yet gets `skillsets.local.toml`, the
  user layer gets `~/.config/skillsets/config.toml` — and an edit, delete or
  content change goes to the file that defines the name (the closest definition
  wins, so that is the effective one).

Every write is validated by loading the merged configuration before it stands;
an invalid result rolls the file back (a just-created file is removed again). The
refusals are the loader's own — an unknown include, a cycle, a table with neither
`sources` nor `include` — plus the write-specific ones: removing the last source
and include of a skillset (delete the skillset instead), adding a source or
include that is already there, and removing one that is not. Managing never
fetches: `sync` still owns updating checkouts.

For a repository that itself publishes skillsets, keep the personal layer out of
the published declaration:

- Put machine-local skillsets in a gitignored file under
  `.config/skillsets/conf.d/` (for example `99-mine.toml`, with the gitignore
  entry to match) instead of editing the committed `skillsets.toml`. The older
  single-file spelling `.config/skillsets.toml` is still read; move its tables
  into `.config/skillsets/config.toml` when you adopt the directory layout, so
  the project has one canonical home.
- To serve extra skills alongside the published ones, create your own skillset
  that *includes* the published name and serve that.
- Do not redefine the same name in a closer file to "add" sources to it: the
  closest definition replaces the whole table, it does not merge — the published
  sources are dropped unless you repeat them. A same-name override is a deliberate
  machine-local replacement, not an addition.

## Link skills into agent directories

The MCP server remains the primary way to provide skills. `link` is an opt-in export
for hosts or tools that only read skills from a directory: it links one skillset's
resolved skills into an agent directory (symlinks on POSIX, copies on Windows).

```bash
skillsets-mcp link --config ./skillsets.local.toml --skillset writing
skillsets-mcp link --global --dir ~/.claude/skills --copy
```

Without `--dir`, the target is `.agents/skills` in the project, or `~/.agents/skills`
with `--global`; `--dir` is repeatable and overrides the default target. `--copy`
copies each skill's effective files (including shaping) and `--symlink` forces links
even on Windows. The command writes a manifest, `.skillsets-links.json`, beside the
skills and records the source skill and content checksum for every path it owns.
Re-runs are idempotent: unchanged skills are left alone, owned skills are replaced when
their source or mode changed, and files or links that are not owned by the manifest
are reported as conflicts and never touched. `--prune` removes manifest-owned skills
that are no longer in the skillset, and `--strict` refuses the whole run before making
changes when any conflict is found. `--skillset` serves the same selection rules as
`serve`/`catalog`; `--offline`, `--locked` and `--trusted-only` apply as elsewhere.

When the target is inside a git repository, its manifest and owned skill names are
ignored through a marked block in `.git/info/exclude`; `.gitignore` is never edited.
The Python API `link`/`unlink` in `src/skillsets_mcp/link.py` exposes the same
ownership model. `unlink` removes only unchanged manifest-owned entries and leaves
modified ones reported as conflicts. Links and copies are an export, not a sync
target: re-run `link` after `sync` when a source update needs to be exported.

## Commands

| Command                      | Does                                                       |
| ---------------------------- | ---------------------------------------------------------- |
| `serve`                      | Serve a skillset (`--skillset`) over stdio (default) or `--transport http`; clones a missing source at its locked commit |
| `catalog`                    | List a skillset's (`--skillset`) skills, in order; clones a missing source at its locked commit |
| `discover`                   | Inspect a source or repository without declaring it (`--json`, `--all`, `--kind`, `--ref`, `--select`, `--exclude`) |
| `check`                      | Validate every declared skillset and verify lock entries (reads the cache only) |
| `validate`                  | Check the declaration alone — no cache, no network (`--skillset`) |
| `sync`                       | Update the cached git sources and remote declarations, and write the lock file (`--frozen` verifies without moving pins) |
| `install`                    | Add the skillsets a repository publishes to your configuration (`--list`, `--json`, `--skillset`, `--namespace`, `--to`, `--pin`, `--ref`, `--force`, `--fallback`) |
| `trust-add`, `trust-remove`, `trust-list` | Manage the user-layer trust allow-list in `~/.config/skillsets/trust.toml` (`trust-add --path` for a local root) |
| `link` | Export one skillset into an agent skills directory (`--skillset`, `--dir`, `--global`, `--copy`, `--symlink`, `--prune`, `--strict`); see [Link skills into agent directories](#link-skills-into-agent-directories) |
| `create-skillset`, `edit-skillset`, `delete-skillset`, `add-source`, `remove-source`, `add-include`, `remove-include` | Maintain skillsets (`--scope`, `--file`, `--source`, `--include`, `--title`, `--description`, `add-source --all`); see [Manage skillsets](#manage-skillsets) |

`check` is the gate to run before serving: it reports missing strict sources, skipped
optional ones, invalid skills, duplicate names, skillsets that fail, shadowed
definitions and skillsets that resolve to zero skills — and exits 1 when anything is
wrong. `serve` and `catalog` clone a git source whose checkout is missing from the
cache and never fetch or update one that is already there, so a host starts on a fresh
machine and a synced machine serves offline; `sync` is what updates the checkouts.
Every command that resolves git sources accepts `--lock PATH`/`SKILLSETS_LOCK` and
`--locked`/`SKILLSETS_LOCKED=1`; see [step 6](#6-clone-on-first-use-sync-to-update).
Every network-capable command accepts `--offline`/`SKILLSETS_OFFLINE=1`, and
`serve`, `catalog`, `check`, `sync` and `install` accept
`--trusted-only`/`SKILLSETS_TRUSTED_ONLY=1`; see
[Security and trust](#security-and-trust).

`validate` (also spelled `validate-skillsets`) checks the declaration without
resolving it — no cache, no network, nothing fetched. It refuses a local source that
leaves the repository it is published from, a source that does not exist, a selection
that matches no local skills, and a skill name that two sources of one closure
provide. Git sources and `kind = "skillsets"` sources are reported as not checked by
`validate`; the schema of a table and the shape of the include graph are refused
earlier, by the loader, so both commands report them the same way. A repository that
publishes skillsets can therefore gate its own declaration in CI, where nothing has
been synced.

Shell completion (after the command is on your `PATH`):

```bash
skillsets-mcp --install-completion
```

## Development

```bash
mise dev        # uv sync -U --dev --all-extras --all-groups
mise test       # uv run pytest (100 % coverage gate)
mise lint       # ruff check --fix --unsafe-fixes
mise typecheck  # ty check src/ tests/
mise spell      # codespell src/ tests/
mise format     # pyreorder + ruff format + ruff import sort
mise all        # test + lint + typecheck + spell + format + format-md + docs
```

A focused run needs `--no-cov` — the coverage gate fails below 100 % on a partial suite:

```bash
```bash
uv run pytest --no-cov tests/test_catalog.py
```

Pre-commit hooks:

```bash
pre-commit install
pre-commit run --all-files
```

Dev features: `mise run add-mcp-servers <agent>` registers the tools and MCP
servers declared in `.config/mise/dev-features/*.toml` and serves the agent
skillsets declared in `.config/skillsets/conf.d/*.toml`.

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
│   ├── config.py               # skillset tables over config_hierarchy
│   ├── declaration.py          # which files a project declares its skillsets in
│   ├── sources.py              # source syntax -> local/git sources
│   ├── cache.py                # cache layout and skills.lock.toml
│   ├── git.py                  # dulwich clone/fetch (no git executable)
│   ├── trust.py                # user-layer trust list and --trusted-only policy
│   ├── sync.py                 # clone or update the cache checkouts
│   ├── install.py              # repository probing and pinned configuration rendering
│   ├── manage.py               # writing skillsets: scope/file targeting, validated writes
│   ├── discover.py             # read-only source inspection and repo-wide skill search
│   ├── link.py                 # opt-in export into agent directories with manifest ownership
│   ├── catalog.py              # discovery, shadowing, skill resolution
│   ├── server.py               # FastMCP server, extension + tools
│   ├── errors.py               # the error hierarchy the CLI reports
│   └── cli/                    # Cyclopts CLI (app, args, commands)
├── tests/                      # Test suite
├── .copier-answers.yml         # Template version tracking
├── pyproject.toml              # uv + hatch + pytest config
├── ruff.toml                   # Linter + formatter config
├── ty.toml                     # Type checker config
├── TOOLS.md                    # Tool usage notes
└── README.md
```

The external [`config-hierarchy`](https://pypi.org/project/config-hierarchy/) package
owns the generic mechanics — discovering the mise-style hierarchy, expanding
`--config` paths, merging tables and reporting duplicates/overrides. It has no FastMCP
or `skillsets_mcp` imports and is published on its own;
`src/skillsets_mcp/config.py` only interprets `[skillsets.<name>]` tables.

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

**macOS is not part of the per-push gate.** The arm64 `macos-latest` pool regularly
fails to hand out a runner: the job queues for about fifteen minutes and is then
cancelled with `steps: []` — it never ran a single command. That cancelled job fails
the whole run, and the nightly schedule was hit by the same stall on 2026-12-14. The
nightly now runs on `macos-15-intel`, whose pool is assigned reliably; a manual
dispatch can still select `macos-latest` to exercise arm64. A failure on a job that
did get a runner is real and worth acting on.

| Workflow | Triggers | Jobs |
|----------|----------|------|
| **CI** (`ci.yml`) | push, PR to main | quality (ruff, ty, codespell) + test matrix (3.14, 3.15-dev on Linux/Windows; `fail-fast: false`) + docs build |
| **macOS** (`macos.yml`) | nightly 04:17 UTC, manual | test matrix (3.14, 3.15-dev) on `macos-15-intel`; `macos-latest` (arm64) by manual choice |
| **Docs** (`docs.yml`) | push to main (docs, README, `zensical.toml`) | builds the Zensical site and deploys it to <https://jr2804.github.io/skillsets-mcp/> |
| **Release** (`release.yml`) | push to main | computes the next calendar version (`YYYY.MM.N`), tags the commit, builds the package, and publishes a GitHub release with the artifacts and notes written from the commit log by `openrouter/free` (OpenRouter) |

Put `[skip release]` in the last commit message to suppress the release path: no tag is
cut and no GitHub release is published.

A repository that publishes skillsets can gate its own declaration in the same place:
`skillsets-mcp validate` needs no cache and no network, so it runs on a fresh
checkout. To gate a synced cache instead, run `skillsets-mcp check --locked` and
`SKILLSETS_LOCKED=1 skillsets-mcp sync --frozen`; pass `--lock`/`SKILLSETS_LOCK` when
the lock file travels with the build.

The release notes use the `OPENROUTER_API_KEY` repository secret (or the `pypi`
environment secret). Without it — or when the request fails — the workflow falls back
to a plain commit list. Set `RELEASE_NOTES_MODEL` to override `openrouter/free`.

## License

MIT — see [LICENSE](LICENSE) for details.

---

Generated from [copier-uv-plus](https://codeberg.org/jr2804/copier-uv-plus).
