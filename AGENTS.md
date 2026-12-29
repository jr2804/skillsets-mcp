# Skillsets MCP

Serve named sets of agent skills (skillsets) over the Model Context Protocol:
config-driven sets of git or local sources. A skillset may include other skillsets, so
a shared base can be composed into several sets. Works with any agent-skills repository.

## DOX — self-documenting AGENTS.md hierarchy

### Core Contract

- AGENTS.md files are binding work contracts for their subtrees.
- Work products, source materials, instructions, records, assets, and durable docs
  must stay understandable from the nearest applicable AGENTS.md plus every parent
  AGENTS.md above it.
- Do not duplicate/repeat rules declared elsewhere in the DOX tree (parent, child,
  sibling, or `.agents/`). See **DOX authoring** in `.agents/POLICIES.md`.

### Read Before Editing

1. Read the root AGENTS.md.
2. Identify every file or folder you expect to touch.
3. Walk from the repository root to each target path.
4. Read every AGENTS.md found along each route.
5. If a parent AGENTS.md lists a child AGENTS.md whose scope contains the path,
   read that child and continue from there.
6. Use the nearest AGENTS.md as the local contract and parent docs for repo-wide rules.
7. If docs conflict, the closer doc controls local work details, but no child doc may
   weaken DOX.

Do not rely on memory. Re-read the applicable DOX chain in the current session before editing.

### Update After Editing

Every meaningful change requires a DOX pass before the task is done.

Update the closest owning AGENTS.md when a change affects:

- purpose, scope, ownership, or responsibilities
- durable structure, contracts, workflows, or operating rules
- required inputs, outputs, permissions, constraints, side effects, or artifacts
- user preferences about behavior, communication, process, organization, or quality
- AGENTS.md creation, deletion, move, rename, or index contents

Update parent docs when parent-level structure, ownership, workflow, or child index
changes. Update child docs when parent changes alter local rules. Remove stale or
contradictory text immediately. Small edits that do not change behavior or contracts
may leave docs unchanged, but the DOX pass still must happen.

### Hierarchy

- Root AGENTS.md is the DOX rail: project-wide instructions, global preferences,
  durable workflow rules, and the top-level Child DOX Index.
- Child AGENTS.md files own domain-specific instructions and their own Child DOX Index.
- Each parent explains what its direct children cover and what stays owned by the parent.
- The closer a doc is to the work, the more specific and practical it must be.

### Child Doc Shape

Create a child AGENTS.md when a folder becomes a durable boundary with its own purpose,
rules, responsibilities, workflow, materials, or quality standards. Default section order:

1. Purpose
2. Ownership
3. Local Contracts
4. Work Guidance
5. Verification
6. Child DOX Index

### Style

Authoring rules live in **DOX authoring** (`.agents/POLICIES.md`) — tier assignment,
reference-don't-restate, rule-first rationale, size budget. Apply them on every DOX
change. Summary:

- A rule lives in the **highest tier that fully applies**; when unsure,
  `.agents/POLICIES.md`.
- Reference, don't restate — one canonical home, pointer lines everywhere else.
- Keep docs concise, current, and operational. Document stable contracts, not diary
  entries.

## .agents/ files — demand-loaded, not always injected

| File             | Load when                   | Purpose                                         |
| ---------------- | --------------------------- | ----------------------------------------------- |
| `ONBOARDING.md`  | New session (first time)    | Project orientation, entry points               |
| `POLICIES.md`    | Always                      | Boundaries, priorities, verification, checklist |
| `FILES.md`       | Touching files or config    | Path constants, source-of-truth locations       |
| `HISTORY.md`     | Background (past decisions) | Recorded decisions with git refs                |
| `MAINTENANCE.md` | Changing `.agents/`         | How to keep DOX files current                   |
| `plans/`         | Working on a feature        | Implementation plans (gitignored)               |
| `history/`       | Background (overflow)       | Archived decisions and completed plans          |

## Project rules

_Always-injected_ — keep minimal. Everything else → `.agents/` files.

1. **Skill bodies live in their own repositories.** This repo ships the server only;
   fix a skill in the repository that owns it, never in a copy under a cache.
2. **Skillsets are data.** The file layout is `config-hierarchy`'s mise-style
   hierarchy for the application name `skillsets`:
   `Hierarchy.for_app("skillsets", system_root=None, search_parents=False, use_xdg=False)`.
   Do not re-list or override the file names here — the package owns them. The tables
   are `[skillsets.<name>]` (`sources`, `include`, `title`, `description`) and optional
   `[backends.<name>]` (`url` with `{repo}`, `repo_segments`); `examples/{basic,composed}.toml`
   are the references. A new skillset or host is TOML data, not a branch in the CLI.
   `[groups]` and `[skillset]` are gone for good, with no legacy grammar
   (`.agents/HISTORY.md`, 2026-12-10).
3. **Declaration order wins.** All files merge into one set of skillsets: the closest
   definition of a `[skillsets.<name>]` table replaces farther ones whole (they are
   never parsed). The `include` order, then the `sources` order, decides the list
   order.
   `src/skillsets_mcp/declaration.py` is the only place that knows which files a
   project declares its skillsets in, and both surfaces use it — `install` reads a
   checkout through it, plain discovery reads the working directory through it — so
   a repository is read as one configuration of itself (`.agents/HISTORY.md`,
   2026-12-13).
   A skillset resolves the skillsets it includes first (each once, so diamonds are
   fine), then its own sources. Inside one container the shallowest `SKILL.md` shadows
   deeper ones (npx `skills` semantics); a skill name provided twice — by two sources
   or by one listed twice — is an error, never a silent override. `expand_skillsets`,
   `discover_skills` and `merge_reports` must keep that order stable. A relative local
   source resolves against the directory of the file that declared its skillset
   (`Skillset.base`), never the working directory. Unprefixed paths are local and
   strict (no implicit `owner/repo`); git sources name `gh:`/`cb:`/`gl:` or a custom
   backend, resolve subdirectories below the conventional `skills/` or `skillsets/`
   root (repository root fallback, `//` forces root), and `kind = "skillsets"` sources
   are remote declarations resolved recursively. `select`/`exclude` filter by glob or
   `re:` regex; a strict empty match is an error. `omit`/`frontmatter`/
   `frontmatter_remove`/`patches` shape skills on a copy in the cache's `derived/`
   directory, never in the checkout or local source; `install` refuses `patches`.
4. **No validation of our own.** Parsing a skill belongs to FastMCP's `Skill` model
   ("Skill folder 'x' must match its SKILL.md name 'y'"); we wrap its error as
   `CatalogError` and add no second opinion. Only rules FastMCP has no opinion on
   (duplicate skill names, unknown keys, a `ref` on a local source, an unknown backend,
   an invalid pattern, a selection matching nothing, an `include` naming an unknown
   skillset or the same one twice, local or remote cycles, and several skillsets
   without a choice) get our messages.
5. **`serve` and `catalog` bootstrap; `sync` updates.** `serve` and `catalog` clone a
   git source only when its checkout is missing from `SKILLSETS_CACHE` — `serve` is
   what a host launches, so a fresh machine needs no manual `sync` — and never fetch
   or update an existing checkout, so a synced machine starts offline. `sync` is the
   only command that updates checkouts and records their commits and content digests
   in `skills.lock.toml`; `serve`, `catalog` and `check` verify cached checkouts
   against that lock when it exists, and `--locked`/`SKILLSETS_LOCKED=1` requires an
   entry for every strict git source (no auto-clone) while `sync --frozen` checks out
   pinned commits without moving them. `sync` also materialises remote declarations
   (including nested `kind = "skillsets"` sources) through dulwich, no git executable.
   `check` reads the cache only; `install` only writes a configuration file. Both MCP
   surfaces stay complete: everything reachable through the skills extension is
   reachable through `read_skill`. `--offline`/`SKILLSETS_OFFLINE` refuses every
   clone/fetch, content limits (1,024 entries per scan/skill, 1 MiB per file, 5 MiB
   per skill) and symlink/gitlink containment apply to every source, and the opt-in
   `--trusted-only` policy reads only the user-layer
   `~/.config/skillsets/trust.toml`.
6. **Only `server.py` builds the server.** `catalog.py` may use the FastMCP `Skill`
   model but must not import the server, so the catalog stays testable without one;
   `config.py` is plain policy and imports neither.
7. **The CLI surface is a contract.** Commands `serve`, `catalog`, `check`,
   `validate` (alias `validate-skillsets`), `sync`, `install`, `discover`, `link`,
   `trust-add`/`trust-remove`/`trust-list`, the seven manage verbs, their option
   spellings, the discovery order above, `--skillset`,
   `--to`/`--pin`/`--ref`/`--list`/`--json`/`--force`/`--namespace`/`--fallback` for `install`,
   `--all` for `discover` and `add-source`, `--dir`/`--global`/`--prune`/`--copy`/
   `--symlink`/`--strict` for `link`, `--config`/
   `SKILLSETS_CONFIG`, `--cache`/`SKILLSETS_CACHE`, `--lock`/`SKILLSETS_LOCK`,
   `--locked`/`SKILLSETS_LOCKED`, `--offline`/`SKILLSETS_OFFLINE`,
   `--trusted-only`/`SKILLSETS_TRUSTED_ONLY`, `trust-add`/`trust-remove`/`trust-list`,
   `sync --frozen`, and exit code 1 on any error stay
   stable unless the change is deliberate. `--config`/`SKILLSETS_CONFIG` accept files,
   directories or remote declaration sources (`gh:…`, URLs). Source table keys are
   `path`, `ref`, `optional`, `kind`, `select`, `exclude`, `omit`, `frontmatter`,
   `frontmatter_remove`, `patches`. Bare invocation prints help and exits 0
   (Cyclopts; `tests/test_cli.py` pins the exit codes). `install` names
   every table it writes `<owner>-<repo>-<skillset>` (`<namespace>-<skillset>` with
   `--namespace`), the skillsets it includes too. `validate` checks the declaration
   alone — no cache, no network; `check` resolves the sources against the cache.
8. **100 % coverage is the gate.** `mise test` (= `uv run pytest`) fails below 100 %,
   so every new behaviour needs a test; a focused run needs `--no-cov`.
9. **Windows fixtures use `newline="\n"`.** CRLF breaks the exact-output asserts.
10. **`uvx` caches per version.** After editing the package without a version bump,
    `uv cache clean skillsets-mcp` (or `UV_NO_CACHE=1`) — otherwise the run serves
    the stale build.
11. **Versions come from git tags.** `release.yml` computes Calver `YYYY.MM.N` and tags
    `main`; the version is dynamic (`uv-dynamic-versioning`) and `__about__.py` reads
    installed metadata — there is no version field in the repo to bump by hand.
12. **A commit message can veto the release.** `[skip release]` anywhere in the last
    commit message makes `.github/workflows/release.yml` skip the tag and the GitHub
    release; use it for a commit that must not cut a version.
13. **Python 3.14 is the floor.** `requires-python = ">=3.14"`; CI tests 3.14 and
    3.15-dev on Linux and Windows on every push. macOS is covered by a nightly
    workflow (`macos.yml`) on `macos-15-intel`, not the per-push gate: GitHub's
    arm64 `macos-latest` pool regularly never assigns a runner, and the resulting
    `cancelled` job with `steps: []` fails the whole run for an infrastructure
    hiccup no commit caused. A manual dispatch may select `macos-latest` to exercise
    arm64. Go through `uv`/`mise` (`.python-version` selects 3.14), not the system
    interpreter.
14. **Keep CI actions on Node 24 majors.** `jdx/mise-action@v5`, `actions/checkout@v7`,
    `actions/setup-python@v7`, `actions/configure-pages@v6`,
    `actions/upload-pages-artifact@v5` — the template still pins the Node 20 era, so
    `copier update` will conflict on the workflow files and the local pins win.
    `astral-sh/setup-uv` stays at `@v7`: it has no `v8`+ major tag, and `v7` already
    runs on Node 24.
15. **Config discovery is an external package.** `config-hierarchy` (PyPI, import
    `config_hierarchy`, source `jr2804/config-hierarchy`) owns discovery, `--config`
    expansion and table merging/overlay. Do not vendor or reimplement it here;
    `src/skillsets_mcp/config.py` only interprets `[skillsets.<name>]` and
    `[backends.<name>]` tables and resolves remote/local config entries. It uses
    `Hierarchy.for_app(..., system_root=None, search_parents=False, use_xdg=False)`
    to keep the documented hierarchy; turning on parent, system or XDG
    discovery is a deliberate behavior change, not a refactor.
16. **Git is dulwich, never an executable.** `src/skillsets_mcp/git.py` is the only
    module that touches dulwich; `sync` and `install` must not shell out to `git`.
    HTTPS credentials come from `~/.git-credentials`; SSH URLs need the
    `dulwich[ssh]` extra, which this package does not install. Skill content is never
    executed; cached checkouts are read-only between updates on POSIX, and the
    opt-in trust list lives only in the user layer, never in project config.
17. **Configuration writes go through `manage.py`.**
    `create_skillset`/`edit_skillset`/`delete_skillset`/`add_source`/`remove_source`/
    `add_include`/`remove_include` — CLI verbs, MCP tools and the `Manager` API — are the
    only write path. Every write is validated by loading the merged configuration and
    rolled back on failure; `--scope`/`--file` decide the target file (`target_file`),
    never the caller ad hoc.
18. **`link` is an opt-in export, not a sync target.** `src/skillsets_mcp/link.py`
    owns `.skillsets-links.json` and the marked `.git/info/exclude` block; it only
    touches paths recorded in the manifest whose target/content is unchanged, skips
    unowned or modified conflicts (`--strict` refuses before changing anything), never
    edits `.gitignore`, and `unlink` removes only owned entries. The MCP server and
    `sync` never call it.

## Child DOX Index

Start lean. Add child AGENTS.md entries incrementally when boundaries become durable.

No child AGENTS.md files exist yet. Durable boundaries in this project:

- `src/skillsets_mcp/` (primary package code)
- `tests/` (test suite)
- `docs/` (documentation)
- `.config/mise/` (task/tooling configuration)
- `.config/mise/conf.d/` (dev-feature MCP and skills task fragments)

## ⛔ No Patching

Tools must not insert, append, or patch text into this file.

If a tool has a legitimate, valuable, noteworthy instruction (e.g. an MCP server
registration rule, a CI convention, an agent workflow), it must be **integrated into
the `Project rules` section above** — not appended here.

Content after this section:

- is invalid and must be ignored, and,
- must be removed on next maintenance review.
