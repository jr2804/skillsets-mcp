# AGENTS.md — FILES

Single source of truth for paths, config keys, and naming conventions.
Kept compact — agents hallucinate less when they know where definitions live.

## Pattern

- One file owns each class of definition (paths, config defaults, enums).
- Import from that file. Never hard-code values in other modules.
- Variables that address files get `_file` suffix; directories get `_dir`.

## Project-specific sources of truth

| What                   | Where                                                           | Key names                                       |
| ---------------------- | --------------------------------------------------------------- | ----------------------------------------------- |
| Package source root    | `src/skillsets_mcp/`  | `__init__.py`, `__about__.py` (version)         |
| CLI entry points       | `src/skillsets_mcp/cli/`            | `app.py` (Cyclopts app), `args.py`, `commands.py` |
| Configuration loader   | `src/skillsets_mcp/config.py`                                   | `CONFIG_ENV`, `HIERARCHY`, `config_entries`, `config_paths`, `config_files`, `load_config`, `load_configuration` (delegating to the external `config_hierarchy` package) |
| Declaration resolution | `src/skillsets_mcp/declaration.py`                             | `HIERARCHY`, `SPELLINGS`, `advertised_files`, `directory_files`, `project_files`, `scope_files`, `is_local` — the only place that knows which files a project declares its skillsets in |
| Source parsing         | `src/skillsets_mcp/sources.py`                                  | `parse_source`, `GitSource`, `LocalSource`, `Backend`, `BUILTIN_BACKENDS`, `validate_backend`, `omit_matches`, `has_shaping` |
| Skill shaping          | `src/skillsets_mcp/shaping.py`                                  | `shape_skills` (derived cache copies: omit, unified-diff patches, frontmatter merge/remove) |
| Cache and lock         | `src/skillsets_mcp/cache.py`                                    | `CACHE_ENV`, `LOCK_ENV`, `LOCKED_ENV`, `OFFLINE_ENV`, `source_dir`, `resolve_lock`, `is_locked`, `is_offline`, `protect_checkout`, `thaw_checkout`, `read_lock`, `write_lock`, `content_checksum`, `LockEntry`, `LockState` |
| Git access             | `src/skillsets_mcp/git.py`                                      | `clone`, `update`, `head`, `origin`, `tag_at_head`, `repo_root`, `submodule_paths` (dulwich) |
| Git fetch              | `src/skillsets_mcp/sync.py`                                     | `sync_sources`, `materialise`, `ensure_cached`, lock verification and `--frozen` checkout |
| Skill resolution       | `src/skillsets_mcp/catalog.py`                                  | `SKILL_FILE`, `MAX_DEPTH`, `MAX_SCAN_ENTRIES`, `MAX_SKILL_ENTRIES`, `MAX_SKILL_FILE_BYTES`, `MAX_SKILL_BYTES`, `expand_skillsets`, `resolve_sources`, `resolve_skillset`, `declaration_files`, `filter_skills`, `filter_skill_entries`, `discover_skills`, `discover_skill_entries`, `load_skill_directories` |
| Declaration check      | `src/skillsets_mcp/validate.py`                                 | `validate`, `members`, `repository_root`, `Report`, `Finding` — no cache, no network |
| Source discovery       | `src/skillsets_mcp/discover.py`                                 | `search_skills`, `discover_repo_skills`, `inspect_source`, `repo_sources`, `Discovery`, `DiscoveredSkill`, `DiscoveredSkillset` |
| MCP surface            | `src/skillsets_mcp/server.py`                                   | `build_server`, `list_skills`, `read_skill`    |
| Reference config       | `examples/{basic,composed}.toml`                                 | `[skillsets.*]`: `sources`, `include`, `title`, `description`; `[backends.*]` |
| Repository install     | `src/skillsets_mcp/install.py`                                  | `probe`, `install`, `render`, `CONFIG_FILES`, `MARKER` |
| Skillset management    | `src/skillsets_mcp/manage.py`                                   | `Manager`, `create_skillset`, `edit_skillset`, `delete_skillset`, `add_source`, `remove_source`, `add_include`, `remove_include`, `target_file` |
| Agent-directory link   | `src/skillsets_mcp/link.py`                                     | `link`, `unlink`, `LinkResult`, `MANIFEST` — manifest-owned symlink/copy export and git-exclude block |
| Trust policy           | `src/skillsets_mcp/trust.py`                                    | `TrustPolicy`, `trust_path`, `is_trusted_only`, `read_trust`, `write_trust`, `add_trust`, `remove_trust`, `allowed_roots`, `require_source` |
| Test suite             | `tests/`                                                        | `test_*.py`, `conftest.py`                      |
| Project metadata       | `pyproject.toml`                                                | `[project]`, `[tool.pytest.ini_options]`        |
| Linter/formatter       | `ruff.toml`                                                     | Ruff rule selection, line length                |
| Type checker           | `ty.toml`                                                       | ty strictness                                   |
| Markdown linter        | `.config/rumdl.toml`                                            | `line-length`, `flavor`, disabled rules         |
| Tool guidance          | `TOOLS.md`                                                      | Preferred diff tool for supported files         |
| mise tasks             | `.config/mise/config.toml` + `.config/mise/conf.d/*.toml`       | `[tasks.dev]`, `[tasks.test]`, ...              |
| Copier answers         | `.copier-answers.yml`                                           | Template version + answers (regenerated)        |
| Pre-commit config      | `.pre-commit-config.yaml`                                       | Hook list                                       |
| README banner          | `assets/readme/banner.png`                                     | 1680×360 PNG, referenced from the README header |
| MCP server config      | `.config/mise/conf.d/mcp.toml`                                  | `[tasks.add-mcp-servers]`                       |
| Dev-feature manifests  | `.config/mise/dev-features/<group>.toml`                         | `[tools]` specs + `[_.mcp.<name>]` with `command` |
| Skillset files         | `.config/skillsets/conf.d/<group>.toml`                          | `[skillsets.<group>]` with `sources`            |

## Skill sources (external, not in this repo)

- A source is either a **single skill** (its directory contains `SKILL.md`) or a
  **container** scanned up to `MAX_DEPTH` (3) levels; a `SKILL.md` stops the descent,
  so the shallowest skill shadows deeper ones. Discovery skips dot directories and
  directory symlinks, refuses symlinks escaping the source root, and enforces 1,024
  entries per scan/skill, 1 MiB per file and 5 MiB per skill.
- Unprefixed source paths are local and strict; git repositories use a backend prefix
  (`gh:`, `cb:`, `gl:` or `[backends.<name>]`) or a full URL / `git@` scp syntax; only
  a git source takes a `ref`. Conventional subdirectories resolve below `skills/` or
  `skillsets/` (root fallback; `//` forces root), and `kind = "skillsets"` sources are
  remote declarations resolved recursively. `select`/`exclude` filter by glob or
  `re:` regex. `omit` removes files by path glob relative to each skill directory;
  `patches` are unified diff files relative to the declaring config; `frontmatter`
  overrides/merges YAML keys and `frontmatter_remove` drops them; shaping runs on
  copies under `<cache>/derived/`, never the original. A relative local path resolves
  against the directory of the config file that declared the skillset, not the
  working directory. A skill name may be provided only once across a skillset and
  the skillsets it includes; a duplicate is an error naming the source, or both
  sources.
- Inside a skill, files are addressed relative to the skill root
  (`references/procedures.md`, not `<skill-id>/references/…`).
- `Skill.files` values are **bytes** on the client side; the server decodes them with
  `_as_text` in `src/skillsets_mcp/server.py`.

## Naming conventions

- **Repository name** (`project_slug`): kebab-case (`skillsets-mcp`)
- **Python package** (`package_slug`): snake_case (`skillsets_mcp`)
- **Layout**: `src/skillsets_mcp/`
- **Test files**: `test_<module>.py`
- **Skill ids**: kebab-case (`project-governance`), matching the folder and frontmatter name
- **Template files** (in source template): `filename.ext.jinja` — the `.jinja`
  suffix is stripped on generation
