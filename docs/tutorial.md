---
title: Tutorial
---

This tutorial builds a skillset configuration from a single skill to a shared,
multi-file setup. Every step is runnable; the commands assume the configuration lives
in the project root (or that you pass `--config`).

## Before you start

You need Python 3.14+ and [uv](https://docs.astral.sh/uv/). The server installs with
`uvx` and needs no `git` executable — git sources are read through
[dulwich](https://www.dulwich.io/):

```console
$ uvx skillsets-mcp --version
2026.12.9
```

A **skill** is a directory with a `SKILL.md` file. A **group** is a named list of
skill sources. A **skillset** is the selection of groups one MCP server exposes.

## 1. Serve a single skill

Start with the smallest configuration: one group, one source, one skillset.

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

`[skillset]` is the single default skillset. `name` is optional (it defaults to the
file stem), and `groups` lists the groups to serve. Because the source path itself
contains a `SKILL.md`, it is treated as exactly one skill.

```console
$ skillsets-mcp catalog
skillset release-notes — 1 skills
  release-notes                    Write release notes from a commit range.
```

`catalog` resolves and prints; `serve` starts the server:

```console
$ skillsets-mcp serve
serving 1 skills for skillset release-notes over stdio
```

Point the source at `./skills` instead and the directory becomes a *container*: every
`SKILL.md` below it is discovered, up to three levels deep.

## 2. Collect skills into a group

A group is the unit you enable or disable. Add sources to it, including git
repositories:

```toml
[groups.writing]
sources = [
  "./skills/release-notes",
  "./skills/changelog",
  "acme/skill-library/skills/editorial",
]
```

Sources keep their order; skills are served in the order the groups and sources are
declared. A git source is not fetched on startup — see [step 6](#6-sync-once-serve-offline).

When the `[skillset]` omits `groups`, every group is served:

```toml
[skillset]
title = "Writing"
```

That is convenient while experimenting, but naming the groups makes the server's
contents explicit and stable when the configuration grows.

## 3. Compose groups

A group may reference other groups as well as sources. This is how a shared baseline is
defined once and reused:

```toml
[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[groups.writing]
groups = ["shared"]
sources = ["./skills/release-notes", "./skills/changelog"]

[skillset]
groups = ["writing"]
```

The `writing` group expands to `shared`, then to its own sources, in that order.

The rules are deliberately strict, because silent ambiguity is worse than a failed
start:

1. Referenced groups come first, in the order listed, then the group's own sources.
2. Every group expands once. A diamond (`a` and `b` both reference `base`) is fine.
3. Referencing the same group twice in one list, referencing an unknown group, or a
   cycle (`a` → `b` → `a`) is an error.
4. A skill name must be unique across the expanded groups. A duplicate is an error
   naming both sources.

## 4. Declare several skillsets

When one configuration should offer different views, declare named skillsets:

```toml
[skillsets.writing]
title = "Writing"
description = "Shared skills plus the writing sources."
groups = ["shared", "writing"]

[skillsets.minimal]
title = "Minimal"
groups = ["shared"]
```

One process serves one skillset. With several declared, the command names it:

```console
$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio

$ skillsets-mcp catalog --skillset minimal
skillset minimal — 2 skills
  ...
```

`check` resolves every declared skillset, so one command validates the whole file.
When only one skillset is declared, `--skillset` is optional. When several are
declared and the flag is missing:

```text
error: several skillsets declared (minimal, writing) — pass --skillset
```

Use the flag as soon as there is a choice: the host configuration then states
explicitly what the server serves.

## 5. Split the configuration across files

Groups and skillsets may live in separate files. A project can use a mise-style
`.config/skillsets/` tree:

```text
my-project/
├── .config/
│   └── skillsets/
│       ├── config.toml
│       └── conf.d/
│           ├── 10-groups.toml
│           ├── 20-writing.toml
│           └── 30-minimal.toml
└── skills/
    └── release-notes/
        └── SKILL.md
```

```toml
# .config/skillsets/conf.d/10-groups.toml — defined once
[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[groups.writing]
groups = ["shared"]
sources = ["./skills/release-notes"]
```

```toml
# .config/skillsets/conf.d/20-writing.toml
[skillsets.writing]
title = "Writing"
groups = ["writing"]
```

```toml
# .config/skillsets/conf.d/30-minimal.toml
[skillsets.minimal]
title = "Minimal"
groups = ["shared"]
```

All files merge into one configuration:

- **Groups** join a single pool. Defining the same group in two files is an error, so a
  group has exactly one definition and every reference is unambiguous.
- **`[skillsets.<name>]`** may be declared in several files; the definition closest to
  the project wins, and `check` lists the overridden ones.
- **`[skillset]`** is the default skillset and follows the same closest-wins rule.
- Files are merged closest first; inside one level, local variants are read first and
  `conf.d/*.toml` loads in reverse alphabetical order (the alphabetically last file
  wins).

The practical use is an overlay: commit the team's `skillsets.toml` and let each
developer add `skillsets.local.toml` with extra groups or a different selection.
Nothing needs to be forked.

## 6. Sync once, serve offline

Git sources are fetched explicitly:

```console
$ skillsets-mcp sync
synced acme/skill-library/skills/shared at 3f2c1ab9d7e4
lock: /home/me/.cache/skillsets/skills.lock.toml

$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio
```

`sync` writes one shallow checkout per repository and ref under `~/.cache/skillsets`
(`--cache` or `SKILLSETS_CACHE` override it) and records the resolved commits in
`skills.lock.toml`. `serve`, `catalog` and `check` only read the cache:

- offline starts work,
- a missing checkout fails with `source '…' is not synced — run skillsets-mcp sync`,
- local sources never need a sync.

An **optional** source (`{ path = "…", optional = true }`) is skipped with a warning
instead of failing; use it for sources that only some developers have, such as an
internal repository.

## How skills are resolved

Resolution is a small, predictable pipeline:

1. Load and merge the configuration files.
2. Select the skillset (`--skillset`, or the only declared one).
3. Expand the selected groups: referenced groups first, then their own sources, each
   group once.
4. Resolve every source:
   - a local path is used as is, and a relative one is resolved from the directory of
     the configuration file that declared the group;
   - a git source is read from the cache (never fetched here);
   - a source path with a `SKILL.md` is one skill;
   - a container is scanned up to three levels; a `SKILL.md` at a shallower level stops
     the scan below it, so the shallowest skill shadows a deeper one.
5. Merge the skills by name. A name that appears twice is an error, unless it is the
   same source providing it twice.

A skillset that resolves to zero skills is an error too — an empty server is almost
always a mistake, so it fails instead of starting silently.

## Why not `.agents/skills/<skill-name>`?

The regular layout copies each skill into the project:

```text
project-a/.agents/skills/release-notes/SKILL.md
project-b/.agents/skills/release-notes/SKILL.md   # which version is this?
```

It is fine for a single tool and a single repository. Across projects, tools and hosts
it breaks down:

| Concern | `.agents/skills/<skill-name>` | Skillsets |
| ------- | ----------------------------- | --------- |
| Source of truth | a copy per project | the skill's own repository |
| Updates | re-copy everywhere | one `sync` |
| Enabling | every file present is active | a skillset selects groups |
| Sharing | copy or symlink per project | one group definition, referenced by every skillset |
| Subfolders | flat `<name>/SKILL.md`; nested trees need flattening | a repo subdirectory or a container scanned up to 3 levels |
| Versions | whatever was copied | commits pinned in `skills.lock.toml` |
| Overrides | edit the copy | `skillsets.local.toml` |
| Several hosts | one folder per host | one MCP server, any host |

The subfolder point is the one that bites first. Many skills repositories keep their
skills under a category (`skills/writing/release-notes`), and a flat loader either
misses them or forces a flattening step that loses the repository's structure. A
skillset source points at the repository subdirectory directly, or at the whole tree
and discovers the skills wherever they are.

The copy model also makes alignment hard: a skill fixed in one project does not reach
the others, and there is no single place to see which version a project uses. With
skillsets, the repository is the source, the lock file records the commit, and every
project selects from the same pool.

## Recipes

### A shared baseline with personal extras

```toml
# skillsets.toml — committed
[groups.shared]
sources = ["acme/skill-library/skills/shared"]

[skillset]
groups = ["shared"]
```

```toml
# skillsets.local.toml — not committed
[groups.extra]
sources = ["./skills/local-experiments"]

[skillsets.personal]
groups = ["shared", "extra"]
```

### One configuration, several products

Declare one skillset per product and register one MCP server per skillset in the host:

```toml
[skillsets.web]
groups = ["shared", "web"]

[skillsets.docs]
groups = ["shared", "docs"]
```

### A monorepo with nested skill trees

Point at the tree once; the container scan finds the skills:

```toml
[groups.internal]
sources = ["./skills"]
```

If two subtrees define the same skill name, the configuration fails and names both
paths — rename one or split the groups instead of relying on an implicit order.

### Pinned external sources

```toml
[groups.review]
sources = [
  { path = "acme/skill-library/skills/review", ref = "v2.1.0" },
  { path = "acme/experimental-skills", optional = true },
]
```

The lock file records the resolved commit of every git source, so a `sync` on another
machine reproduces the same content.

## Troubleshooting

| Message | Cause and fix |
| ------- | ------------- |
| `no configuration found — create …` | Run from the project root, or pass `--config <file>`. |
| `several skillsets declared (…) — pass --skillset` | Add `--skillset <name>` to `serve` or `catalog`; `check` needs no flag. |
| `unknown skillset 'x' — declared: …` | The name is not declared; check the table key. |
| `source '…' is not synced — run skillsets-mcp sync` | Run `sync`, or mark the source `optional = true`. |
| `group 'x' is defined twice: …` | Two files define the same group; keep one definition and reference it. |
| `groups form a cycle: a -> b -> a` | Remove the back-reference. |
| `skill 'x' is provided by both … and …` | Two sources provide the same skill name; split the groups or rename one skill. |
| `skillset 'x' resolved to 0 skills — run skillsets-mcp sync` | Nothing resolved: sync, check the paths, or check that the directories contain `SKILL.md`. |

## Next steps

- [Configuration hierarchy](https://github.com/jr2804/config-hierarchy) — the discovery
  and merge rules in detail.
- [Install from a repository](https://github.com/jr2804/skillsets-mcp#install-from-a-repository) — add a
  repository's published skillsets to your global configuration.
- [API reference](reference/api.md) — the package symbols.
