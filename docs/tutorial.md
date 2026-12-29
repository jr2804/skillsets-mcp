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

A **skill** is a directory with a `SKILL.md` file. A **skillset** is a named set of
skill sources — local directories or git repositories — and it may include other
skillsets. One MCP server serves one skillset.

## 1. Serve a single skill

Start with the smallest configuration: one skillset, one source, one skill.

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

The table key is the skillset's name. Because the source path itself contains a
`SKILL.md`, it is treated as exactly one skill.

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

## 2. Collect skills into a skillset

A skillset is the unit you enable or disable. Add sources to it, including git
repositories:

```toml
[skillsets.writing]
sources = [
  "./skills/release-notes",
  "./skills/changelog",
  "gh:acme/skill-library/editorial",
]
```

Sources keep their order; skills are served in the order they are declared. A git
source is not fetched on startup — see [step 6](#6-clone-on-first-use-sync-to-update).

`release-notes` and `writing` are two skillsets now, so pass `--skillset writing` to
serve the new one — after a `sync`, because it names a git source.

## 3. Compose skillsets

A skillset may include other skillsets as well as list sources. This is how a shared
baseline is defined once and reused:

```toml
[skillsets.shared]
sources = ["gh:acme/skill-library/shared"]

[skillsets.writing]
include = ["shared"]
sources = ["./skills/release-notes", "./skills/changelog"]
```

The `writing` skillset expands to `shared`, then to its own sources, in that order.

The rules are deliberately strict, because silent ambiguity is worse than a failed
start:

1. Included skillsets come first, in the order listed, then the skillset's own sources.
2. Every skillset expands once. A diamond (`a` and `b` both include `base`) is fine.
3. Including the same skillset twice in one list, including an unknown skillset, or a
   cycle (`a` → `b` → `a`) is an error.
4. A skill name must be unique across the expanded skillsets. A duplicate is an error
   naming both sources.

## 4. Declare several skillsets

When one configuration should offer different views, declare named skillsets:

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

One process serves one skillset. With several that can be served, the command names
it:

```console
$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio

$ skillsets-mcp catalog --skillset minimal
skillset minimal — 2 skills
  ...
```

`check` resolves every declared skillset, so one command validates the whole file.
When only one skillset is left that nothing includes, `--skillset` is optional. When
several can be served and the flag is missing:

```text
error: several skillsets can be served (minimal, writing) — pass --skillset
```

A skillset that others include is still servable on its own: `--skillset shared`
serves only the shared skills.

Use the flag as soon as there is a choice: the host configuration then states
explicitly what the server serves.

## 5. Split the configuration across files

Skillsets may live in separate files. A project can use a mise-style
`.config/skillsets/` tree:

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
# .config/skillsets/conf.d/10-shared.toml — defined once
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

A relative local path resolves from the directory of the file that declares its
skillset: from `conf.d/`, the project's `skills/release-notes` is
`../../../skills/release-notes`. These fragments name git sources instead.

All files merge into one configuration:

- **`[skillsets.<name>]`** may be declared in several files; the definition closest to
  the project wins, and `check` reports the overridden ones.
- In short: `skillsets.local.toml` beats `skillsets.toml`, which beats
  `.config/skillsets/config.toml` and its `conf.d/*.toml` fragments — among those the
  alphabetically last file wins — which beat the same files in `~/.config/skillsets`.
  Parent directories are not searched; the README's "Configuration discovery" lists
  every file.

The practical use is an overlay: commit the team's `skillsets.toml` and let each
developer add `skillsets.local.toml` with extra skillsets or a closer definition of
one. Nothing needs to be forked.

## 6. Clone on first use, sync to update

The first `serve` or `catalog` clones every git source the served skillset needs — no
manual `sync` beforehand — and later runs read the cache without fetching. `sync` is
the explicit update:

```console
$ skillsets-mcp sync
synced gh:acme/skill-library/shared at 3f2c1ab9d7e4
lock: /home/me/.cache/skillsets/skills.lock.toml

$ skillsets-mcp serve --skillset writing
serving 4 skills for skillset writing over stdio
```

`sync` writes one shallow checkout per repository and ref under `~/.cache/skillsets`
(`--cache` or `SKILLSETS_CACHE` override it) and records the resolved commit and a
content digest (`sha256:` over sorted paths and bytes, excluding `.git`) in
`skills.lock.toml`. `serve`, `catalog` and `check` verify the cached checkout against
that entry, clone a missing checkout at the locked commit, and never update an
existing checkout:

- offline starts work once the cache holds the sources,
- a cache checkout at another commit or with a modified file fails verification and
  tells you to run `sync` — or remove the modified checkout and sync again,
- `sync` is the update: `serve` and `catalog` never fetch an existing checkout,
- `check` never fetches and reports `source '…' is not synced — run skillsets-mcp sync`,
- local sources never need a sync.

For reproducible or CI runs, pass `--lock PATH` (or `SKILLSETS_LOCK`) to use a lock
file outside the cache. `--locked` (or `SKILLSETS_LOCKED=1`) makes `serve`, `catalog`,
`check` and `sync` require a lock entry for every strict git source and refuse to
clone a missing checkout. `sync --frozen` checks out the locked commit without moving
the pin, verifies the digest, and fails when an entry is missing.

An **optional** source (`{ path = "…", optional = true }`) is skipped with a warning
instead of failing; use it for sources that only some developers have, such as an
internal repository.

`sync` also materialises remote declaration sources — `--config gh:owner/repo`, a full
URL, or a `kind = "skillsets"` source — and every nested declaration they reach. The
declaration files themselves come from the cache; `serve` and `catalog` clone a missing
declaration on the way, and `check` reports it as not synced.

## Source syntax

A source string is one of:

- **local** — absolute, `./`, `../`, `~/`, or any unprefixed relative path. There is
  no implicit `owner/repo` git shorthand; unprefixed paths are local and strict.
- **backend-qualified git** — `gh:owner/repo`, `cb:owner/repo`, `gl:group/…`, or a
  custom `[backends.<name>]` host. Append `@ref` to pin a ref.
- **full URL** — `https://…`, `git@host:…`, `file://…`, including `/tree/<ref>/<path>`
  URLs.
- **a table** for options: `{ path = "…", ref = "…", optional = true, kind = "skills",
  select = "…", exclude = […], omit = […], frontmatter = { … },
  frontmatter_remove = […], patches = […] }`.

Repository subdirectories are relative to a conventional root: `skills/` for
`kind = "skills"` (the default), `skillsets/` for `kind = "skillsets"`. When that
directory does not exist the repository root is used instead. `//` forces a
repository-root path (`gh:owner/repo//tools/shared`), and an explicit conventional
prefix is accepted (`gh:owner/repo/skills/shared`). `gl:` has no fixed repository
depth: everything after `gl:` is the repository path unless `//` separates a
subdirectory.

`select` and `exclude` narrow a source's skills by name. Each takes a glob string or
a list of globs; a pattern starting with `re:` is a regular expression. A strict
source whose selection matches nothing is an error; an `optional = true` source is
skipped with a warning.

The four shaping keys adjust a source's skills without editing the repository or
local directory: `omit` removes files matching a path glob relative to each skill
directory (`references/**`, `**/*.tmp`, never `SKILL.md`); `frontmatter` overrides
YAML frontmatter keys (nested tables merge, scalars and lists replace);
`frontmatter_remove` deletes keys; and `patches` lists unified diff files resolved
relative to the configuration file that declared the skillset. An omit pattern that
matches nothing is an error. The shaped skills live in `derived/` under the cache,
keyed by content and options, and `sync` clears that directory. For example:

```toml
[skillsets.review]
sources = [{
  path = "acme/skill-library/skills/review",
  omit = ["references/**"],
  frontmatter = { description = "Review changes with the team checklist." },
  frontmatter_remove = ["experimental"],
  patches = ["patches/review.patch"],
}]
```

`install` refuses a source that uses `patches` because it copies only the
configuration, not the patch files; keep patched sources in a local configuration.
The manage CLI verbs and MCP tools accept the same shaping options.

`kind = "skillsets"` reads the source as a remote declaration rather than a set of
skills: its configuration files are loaded from the cache, and its skillsets become
skillsets of the current configuration. It is resolved recursively, with a cycle
reported as an error.

## How skills are resolved

Resolution is a small, predictable pipeline:

1. Load and merge the configuration files.
2. Select the skillset (`--skillset`, or the only one nothing includes).
3. Expand it: the skillsets it includes first, then the skillset itself, each once.
4. Resolve every source:
   - a local path is used as is, and a relative one is resolved from the directory of
     the configuration file that declared the skillset;
   - a git source is read from the cache; `serve` and `catalog` clone a missing one
     before this step and never update an existing one;
   - a source path with a `SKILL.md` is one skill;
   - a container is scanned up to three levels; a `SKILL.md` at a shallower level stops
     the scan below it, so the shallowest skill shadows a deeper one.
   - shaping (`omit`, `patches`, frontmatter) runs on a derived copy before the
     skill is loaded, never on the original source.
5. Merge the skills by name. A name provided twice is an error, whether two sources or
   one source listed twice provides it.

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
| Enabling | every file present is active | a skillset selects sources |
| Sharing | copy or symlink per project | one skillset definition, included by every skillset that needs it |
| Subfolders | flat `<name>/SKILL.md`; nested trees need flattening | a repo subdirectory or a container scanned up to 3 levels |
| Versions | whatever was copied | commits and content digests pinned in `skills.lock.toml` |
| Overrides | edit the copy | `skillsets.local.toml` |
| Several hosts | one folder per host | one MCP server, any host |
| Agent-directory export | manual copies or symlinks | opt-in `link` with a manifest of owned paths |

The subfolder point is the one that bites first. Many skills repositories keep their
skills under a category (`skills/writing/release-notes`), and a flat loader either
misses them or forces a flattening step that loses the repository's structure. A
skillset source points at the repository subdirectory directly, or at the whole tree
and discovers the skills wherever they are.

The copy model also makes alignment hard: a skill fixed in one project does not reach
the others, and there is no single place to see which version a project uses. With
skillsets, the repository is the source, the lock file records the commit, and every
project selects from the same pool. A host that cannot consume skills over MCP can
still use the opt-in `link` export below; the MCP server remains the primary path.

## Recipes

### Where a repository declares its skillsets

A repository that publishes skillsets declares them once. The spellings, in the
order they are read:

```text
pyproject.toml     [tool.skillsets] configs = [...]   names the files outright
skillsets/*.toml   many skillsets, one file each
skillsets.toml     one or a few skillsets
.config/skillsets.toml
.config/skillsets/config.toml + conf.d/*.toml
```

`skillsets.toml` is the default to scaffold: it is the smallest thing that works,
in a file every surface already reads. `skillsets/` is for a repository with many
skillsets — one file each, so a reviewer reads one skillset at a time.

Every file that exists is read, and they merge into one configuration, so a
`skillsets/` directory is one document split across files: a name two files
declare counts once, the closer file winning, and `check` reports the one it
shadowed. `install` publishes exactly what `catalog` lists inside the repository.

`[tool.skillsets] configs` is the explicit override — it names the files, and
those files are the whole declaration:

```toml
[tool.skillsets]
configs = ["skillsets/base.toml", "skillsets/writing.toml"]
```

It must name files inside the repository, never a machine-local variant
(`name.local.toml`, `.name.toml`, `.name.local.toml`) — those are one machine's
edits, and `install` refuses to publish them.

A relative source resolves against the directory of the file that declares it, so
`skillsets/all.toml` says `../skills` while a root `skillsets.toml` says
`./skills`.

### A shared baseline with personal extras

```toml
# skillsets.toml — committed
[skillsets.shared]
sources = ["gh:acme/skill-library/shared"]

[skillsets.writing]
include = ["shared"]
sources = ["./skills/release-notes"]
```

```toml
# skillsets.local.toml — not committed
[skillsets.extra]
sources = ["./skills/local-experiments"]

[skillsets.personal]
include = ["shared", "extra"]
```

### One configuration, several products

Declare one skillset per product and register one MCP server per skillset in the host:

```toml
[skillsets.web]
title = "Web"
include = ["shared"]
sources = ["gh:acme/skill-library/web"]

[skillsets.docs]
title = "Docs"
include = ["shared"]
sources = ["gh:acme/skill-library/docs"]
```

### A monorepo with nested skill trees

Point at the tree once; the container scan finds the skills:

```toml
[skillsets.internal]
sources = ["./skills"]
```

If two subtrees define the same skill name, the configuration fails and names both
paths — rename one, or point two skillsets at the subtrees and serve them separately
instead of relying on an implicit order.

### Pinned external sources

```toml
[skillsets.review]
sources = [
  { path = "gh:acme/skill-library/review", ref = "v2.1.0" },
  { path = "gh:acme/experimental-skills", optional = true },
]
```

The lock file records the resolved commit and content digest of every git source, so
a `sync` on another machine reproduces the same content. A modified cache fails
verification; `sync --frozen --lock <file>` restores the locked commits without moving
them.

### A custom host and a remote declaration

```toml
[backends.mine]
url = "https://git.example.com/{repo}.git"
repo_segments = 2   # how many leading segments name the repository; omit for the whole path

[skillsets.team]
sources = [
  "mine:team/library/guide",
  { path = "gh:acme/skillsets/team", kind = "skillsets", select = ["team-*"] },
]
```

`mine:team/library/guide` resolves `guide` below the conventional `skills/` root in
that repository.
The `kind = "skillsets"` source reads the declaration published by
`acme/skillsets` under its `skillsets/` directory; `select = ["team-*"]` keeps only
matching skillset names, and `sync` materialises the declaration and its sources.

### Maintain skillsets instead of editing TOML by hand

The `create-skillset`, `edit-skillset`, `delete-skillset`, `add-source`,
`remove-source`, `add-include` and `remove-include` commands maintain the
configuration, and the served server exposes the same seven operations as MCP
tools (`create_skillset` and friends) — handy when an agent should set a project
up itself:

To see what a repository offers before adding it:

```bash
skillsets-mcp discover gh:acme/skill-library
skillsets-mcp discover gh:acme/skill-library --all --json
```

`--all` searches the whole checkout instead of only the conventional `skills/` root, and
`discover` accepts `--kind skillsets` to inspect a repository's published declarations.
When adding sources, `add-source <skillset> <repo> --all` adds one pinned source per
discovered skill directory rather than one container source.

```bash
skillsets-mcp create-skillset scratch --source ./skills/changelog
skillsets-mcp add-include scratch writing
skillsets-mcp edit-skillset scratch --title Scratch
skillsets-mcp remove-source scratch gh:acme/skill-library/editorial
```

Writes land in the project scope by default (`--scope user` targets
`~/.config/skillsets`, `--file <path>` names the exact file), in the closest file
that already declares skillsets — a project that declares none yet gets
`skillsets.local.toml`. Each write is validated by loading the merged
configuration and rolled back when the result would not load. A server that made
the change through its tools reloads in place and reports how many skills it now
serves.

When the repository itself publishes skillsets, keep personal additions out of
the committed declaration: put them in a gitignored `.config/skillsets/conf.d/`
file (the older `.config/skillsets.toml` spelling still works, but
`.config/skillsets/config.toml` is the canonical home for the directory layout)
as their own skillset that *includes* the published name. Redefining the same
name in a closer file does not add sources — the closest definition replaces
the published table whole.

### Link skills into an agent's directory

For a host or tool that only reads a skills directory, export one skillset instead of
pointing it at an MCP server:

```bash
skillsets-mcp link --skillset writing
skillsets-mcp link --global --dir ~/.claude/skills --copy
```

`link` resolves the skillset exactly like `serve` and `catalog` (including `include`,
`select`/`exclude` and shaping), then symlinks the effective skill directories into
`.agents/skills` in the project — or `~/.agents/skills` with `--global`, or each
`--dir` you pass. It uses symlinks on POSIX and copies on Windows; `--copy` and
`--symlink` force either mode. Copies contain only the skill files, with shaping
already applied.

It records what it owns in `.skillsets-links.json` beside the skills, with the source
and a content checksum for each entry. Re-running updates owned links/copies when the
source or mode changes, leaves unchanged ones alone, and never touches a path it does
not own: an existing unowned file or link is reported as a conflict and skipped.
`--prune` removes owned skills no longer in the skillset; `--strict` stops before
changing anything if any conflict exists. When the target is in a git repository, the
manifest and owned skill names are ignored through a marked `.git/info/exclude` block
— `.gitignore` is not modified. Re-run `link` after `sync` to refresh exported
updates; `link` itself never fetches.

## Troubleshooting

| Message | Cause and fix |
| ------- | ------------- |
| `no configuration found — create …` | Run from the project root, or pass `--config <file>`. |
| `several skillsets can be served (…) — pass --skillset` | Add `--skillset <name>` to `serve` or `catalog`; `check` needs no flag. |
| `unknown skillset 'x' — declared: …` | The name is not declared; check the table key. |
| `… skillset 'x': needs 'sources', 'include', or both` | The table is empty; add a `sources` or an `include` list. |
| `…: unknown key(s): … — expected: skillsets` | The file carries a table other than `[skillsets.<name>]`; only those are read. |
| `skillset 'x' includes unknown skillset(s) … — known: …` | `include` names a skillset no file declares; check the table key it spells. |
| `skillset 'x' includes 'y' twice` | Name each skillset once in an `include` list. |
| `skillsets form a cycle: a -> b -> a` | Remove the back-reference. |
| `source '…' is not synced — run skillsets-mcp sync` | Reported by `check`; `serve` and `catalog` clone a missing checkout themselves. Run `sync`, or mark the source `optional = true`. |
| `source './skills' is a local path and cannot pin a ref` | Remove `ref` or `@ref` from a local path; only git sources can be pinned. |
| `source '…' names unknown backend 'x' — known: …` | Use a built-in (`gh`, `gl`, `cb`) or declare `[backends.x]`. |
| `source '…' matched no skills` | `select`/`exclude` matched nothing (or the source is empty); fix the patterns, or mark the source `optional = true`. |
| `source '…': omit pattern '…' matched no files` | The `omit` glob matched no file in any skill of the source; fix the pattern. |
| `source '…': patch '…': …` | A patch file is missing, not UTF-8, or does not apply; check the `patches` path relative to the declaring config and the diff context. |
| `remote skillset sources form a cycle: …` | Remove the back-reference between remote declarations. |
| `skill 'x' is provided by both … and …` | Two sources provide the same skill name; move one to a skillset the other does not include, or rename one skill. |
| `skillset 'x' resolved to 0 skills — run skillsets-mcp sync` | Nothing resolved: sync, check the paths, or check that the directories contain `SKILL.md`. A skillset with only local sources drops the `— run …` part. |
| `skipped <name>: exists and is not owned by skillsets-mcp` (from `link`) | An unowned file or link is in the target; move it away or pass another `--dir`. `--strict` makes conflicts fail the run before changes. |
| `--copy and --symlink cannot be combined` | Pass at most one mode flag; the default is symlink on POSIX and copy on Windows. |

## Next steps

- [Configuration hierarchy](https://github.com/jr2804/config-hierarchy) — the discovery
  and merge rules in detail.
- [Install from a repository](https://github.com/jr2804/skillsets-mcp#install-from-a-repository) — add a
  repository's published skillsets to your global configuration.
- [API reference](reference/api.md) — the package symbols.
