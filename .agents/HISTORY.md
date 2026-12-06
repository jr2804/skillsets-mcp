# AGENTS.md — HISTORY

Recorded decisions with git references. Read when relevant to current task.
Acts as simple long-term memory for the project.

## Format

| Date       | Decision   | Rationale   | Git ref          |
| ---------- | ---------- | ----------- | ---------------- |
| YYYY-MM-DD | [describe] | [why]       | [commit hash/tag] |

## Guidance

- Record decisions that would be costly to rediscover.
- Note false turns and why they were rejected.
- Link to relevant commits.
- Keep entries brief — enough to reconstruct reasoning.
- When this file grows too large, archive older entries to
  `.agents/history/` and leave a pointer here.

## Decisions

| Date | Decision | Rationale | Git ref |
| ---- | -------- | --------- | ------- |
| 2026-11-17 | Migrate onto the `copier-uv-plus` template (MODE C, template `2026.11.3`) | One move brings the DOX rail, mise tasks, ruff/ty, Zensical docs, and CI; the `sdo-skills` and `sdo-writer` siblings already run on it | `bf0b1be` |
| 2026-11-17 | Port the CLI from Typer to Cyclopts | The template standardizes on Cyclopts; Typer leaves the dependency set and `typer.testing.CliRunner` has no Cyclopts equivalent, so the CLI tests call `app([...])` directly and expect `SystemExit` | `bf0b1be` |
| 2026-11-17 | Calendar versioning (`YYYY.MM.N` tags) with `uv-dynamic-versioning` | The version comes from the git tag, so releases repeat every month without a manual bump; the static `0.1.0` in `pyproject.toml` is gone | `bf0b1be` |
| 2026-11-17 | Keep `uv.lock` and `.copier-answers.yml` tracked | The lock file makes installs reproducible, and the answers file is what `copier update` reads — the template ignores both, this repo does not | `bf0b1be` |
| 2026-11-17 | Accept one CLI difference: no arguments prints help and exits 0 | Typer's `no_args_is_help` exited 2, Cyclopts exits 0. Command names, option spellings, output formats and the exit code 1 on a catalog error are unchanged | `bf0b1be` |
| 2026-11-17 | Gate the release workflow on `[skip release]` in the last commit message | A local edit of the template's `release.yml`: a `check` job reads the message and the `release` job only runs when it finds no marker, so a commit can veto its own tag and release | `a4f11da` |
| 2026-11-17 | Bump the CI actions to Node 24 majors | The template still pins `jdx/mise-action@v2` and friends, which GitHub now reports as deprecated Node 20 runtimes. The local pins (`mise-action@v5`, `checkout@v7`, `setup-python@v7`, `configure-pages@v6`, `upload-pages-artifact@v5`; `setup-uv` stays at `@v7`, which already runs on Node 24 and has no `v8`+ major tag) win over the template, so `copier update` will conflict on the three workflow files | `b8bb1a7` |
| 2026-11-17 | Enable GitHub Pages for the docs site | `docs.yml` deploys with the GitHub Actions source, but Pages was never switched on for this repository, so every docs run failed in "Setup Pages". The site is now live at `jr2804.github.io/sdo-skills-mcp` | `b8bb1a7` |
| 2026-11-17 | Require Python >= 3.14 and drop 3.13 from the CI matrix | The repo pins CPython 3.14 (commit `af24ca3`); the template's default matrix still tested 3.13, which cannot install the package | `bf0b1be` |
| 2026-11-17 | Correct two false claims in the old root `AGENTS.md` | "shallowest path wins inside a root" is wrong (the first path in sorted path order wins) and "catalog.py stays free of MCP types" is wrong (it uses the FastMCP `Skill` model — only the server import is forbidden) | `bf0b1be` |
| 2026-11-18 | Correct the mise command maps in ONBOARDING, POLICIES and README | The template text claimed `mise lint` covers ruff + ty + codespell; actually `lint` is ruff-only, `typecheck` (ty) is in neither `mise all` nor CI, `all` adds spell/format-md/docs, and the README's `docs-serve`/`docs-build` tasks never existed | `bf0b1be` |
| 2026-11-18 | Adopt beads (`bd`) for issue tracking — embedded Dolt mode, prefix `sdo` | Dolt gives git-like issue sync riding the existing origin (`refs/dolt/data`, no extra remote), and beads' shared-server mode can later serve every local project from one Dolt instance with one database per project | `25d270a` |
| 2026-11-18 | Enable the template's CSV dev-features machinery (`include_mcp_tasks=true`, `feature_groups: tracking`) | Brings `mise run add-skills` / `add-mcp-servers` driven by `.config/mise/data/*.csv`; only the 3 tracking rows are `enabled=1` (beads, dolt, beads-mcp), everything else is present but off. Template side swept `uv.lock`, `README.md` and `FILES.md` on merge — restored from the pre-update commit; first attempt (stashed tree) had silently replaced the whole CLI with template demo code and was reset away | `e75bec2` |
| 2026-11-18 | Move the beads database to the private remote `jr2804/beads-sdo-skills-mcp` | This repo will go public and beads data must stay private; Dolt history always publishes to the fixed ref `refs/dolt/data`, so one git repo cannot hold several projects' databases — per-project private repos are the model. The ref was deleted from origin after the move (moving ≠ scrubbing); bd's remote is named `origin` (its default) even though it points at the private repo | `abab60d` |
| 2026-11-19 | Point beads at this repo's own origin (`refs/dolt/data`) | The Garage S3 backend failed in the field: bd's embedded Dolt cannot speak `s3://`, and the Cloudflare proxy strips the Go-SDK headers Dolt's SigV4 signature covers; self-hosted Dolt servers were ruled out by the https-only transport requirement. Owner decision: the beads database rides this public repo's dedicated ref — created issues are publicly fetchable | `80fc084` |
| 2026-12-03 | Pivot from the SDO-specific `sdo-skills-mcp` to the generic `skillsets-mcp`: `conf.d/*.toml` config (groups of git/local sources, profiles composing them), `sync` materialises sparse git checkouts into `SKILLSETS_CACHE` and writes `skills.lock.toml`, `serve` never fetches; commands renamed to `list_skills`/`read_skill` | The `opencode-sdo-writer` installer (the only consumer of the packaged profiles) was folded into this server, and the same idea — named groups of skills — is useful for any agent-skills repository, not just ETSI/3GPP/ITU-T. Keeping profiles as data but moving them out of the wheel makes the server reusable without a release per profile | `e8b6f74` |
| 2026-11-19 | Drop the committed `uv.lock` — optimistic dependency resolution | At project start versions float freely: `uv sync`/`uv run` resolve the latest in-range releases on every machine and in CI; the local lockfile is regenerated but gitignored. A committed lock had begun to churn (transitive floats on every `uv run`) while CI pinned stale versions | `b5448bb` |
| 2026-12-04 | Replace profiles with the mise-style config hierarchy: discovered files merge into one group pool, the closest `[skillset]` selects groups, duplicate groups and skill names are errors | Profiles duplicated configuration per process and forced one file per host; the mise hierarchy (project files, then `.config/skillsets`, then `~/.config/skillsets`) makes a skillset a file, lets groups be shared across files, and matches how developers already configure tools. `--config`/`SKILLSETS_CONFIG` replaces discovery for tests and explicit wiring | `90e360e` |
| 2026-12-04 | Extract the generic layer into the `config-hierarchy` uv workspace package | The hierarchy is not skillset-specific: any tool wants project files, `config.toml` + `conf.d`, and first-wins/duplicate reporting. A dependency-free package with no FastMCP or `skillsets_mcp` imports can be released on PyPI without forking the logic; `skillsets_mcp.config` shrinks to interpreting `[groups]` and `[skillset]` | `b995bf4` |
| 2026-12-05 | Rename the extracted package to `layered-config-toml` (import `layered_config`) | "layered-config" reads better than "config-hierarchy"; the plain name is taken on PyPI by an unrelated INI/ConfigParser tool, so the distribution carries a `-toml` suffix while the repo directory stays `packages/layered-config` | `ff933e3` |
| 2026-12-05 | Rename the extracted package back to `config-hierarchy` | The owner will reserve the plain `config-hierarchy` name on PyPI, so the `layered-config-toml` workaround is dropped before any release; directory and import name return to `packages/config-hierarchy` / `config_hierarchy` | `7753432` |
| 2026-12-06 | Depend on the published `config-hierarchy` package and delete the duplicate workspace copy | The extracted project now ships Rust-backed wheels from `jr2804/config-hierarchy`; integrating it removes a second implementation. An explicit `Hierarchy` keeps the six-level skillsets layout and disables parent/system discovery; the package's local `config.toml` variants and reverse-alphabetical `conf.d` precedence are adopted | `501d346` |
| 2026-12-06 | Update `config-hierarchy` to 2026.12.4 and build the layout with `for_app` | 2026.12.4 ships `py.typed` and free-threaded wheels but changes `Hierarchy` to plural directory tuples. `for_app("skillsets", system_root=None, search_parents=False, use_xdg=False)` keeps the six-level layout without hand-constructing the dataclass; XDG stays disabled so the documented `~/.config/skillsets` user layer does not move | `48461b3` |
