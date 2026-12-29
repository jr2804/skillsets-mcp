"""The skillsets-mcp commands."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from skillsets_mcp import declaration, manage
from skillsets_mcp import discover as discovery
from skillsets_mcp import install as installer
from skillsets_mcp import link as linking
from skillsets_mcp import trust as trustlist
from skillsets_mcp import validate as validator
from skillsets_mcp.cache import LockState, is_locked, is_offline, read_lock, resolve_cache, resolve_lock, source_dir
from skillsets_mcp.catalog import (
    SourceReport,
    declaration_files,
    expand_skillsets,
    merge_reports,
    resolve_skillset,
    resolve_sources,
)
from skillsets_mcp.cli import args
from skillsets_mcp.config import Config, Skillset, config_entries, config_files, config_paths, load_config, load_configuration
from skillsets_mcp.errors import CatalogError, ConfigError, SkillsetsError, SyncError
from skillsets_mcp.server import build_server
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource, is_selected, parse_source
from skillsets_mcp.sync import ensure_cached, materialise, sync_sources

#: How every unsynced-source refusal ends; the one phrase ``sync`` can actually fix.
_SYNC = "run skillsets-mcp sync"


def catalog(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    skillset: args.SkillsetOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    json_: args.JsonOption = False,
) -> None:
    """List the skills one skillset serves."""
    offline = is_offline(offline)
    try:
        cache_root = resolve_cache(cache)
        lock_state = _lock_state(cache_root, lock, locked)
        trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
        loaded = _bootstrap(config, cache_root, skillset, lock_state=lock_state, offline=offline, trust=trust)
        resolution = resolve_skillset(loaded, cache_root, skillset, lock=lock_state, offline=offline)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if json_:
        origins = {skill.name: report.source.locator for report in resolution.sources for skill in report.skills}
        payload = {
            "skillset": resolution.skillset.name,
            "title": resolution.skillset.title,
            "description": resolution.skillset.description,
            "skills": [
                {
                    "name": skill.name,
                    "description": skill.description,
                    "source": origins.get(skill.name),
                }
                for skill in resolution.skills
            ],
        }
        print(json.dumps(payload, indent=2))
        return
    _warn_shadowed(loaded)
    _report_skipped(resolution.sources)
    print(f"skillset {resolution.skillset.name} — {len(resolution.skills)} skills")
    for skill in resolution.skills:
        first_line = skill.description.splitlines()[0] if skill.description else "(no description)"
        print(f"  {skill.name:32} {first_line[:96]}")


def check(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    json_: args.JsonOption = False,
) -> None:
    """Resolve every skillset, reporting drift."""
    offline = is_offline(offline)
    try:
        cache_root = resolve_cache(cache)
        lock_state = _lock_state(cache_root, lock, locked)
        trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
        loaded = load_configuration(config, cache_root=cache_root, lock=lock_state, offline=offline)
        if trust is not None:
            _enforce_trust_tree(loaded, cache_root, trust)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if not json_:
        _warn_shadowed(loaded)
    problems: list[str] = []
    rows: list[dict[str, object]] = []
    by_name: dict[str, dict[str, object]] = {}
    if not json_:
        print(f"{len(loaded.skillsets)} skillset(s) from {len(loaded.files)} file(s)")
    reports: dict[str, list[SourceReport]] = {}
    failed: set[str] = set()
    for name in sorted(loaded.skillsets):
        skillset = loaded.skillsets[name]
        row: dict[str, object] = {
            "name": name,
            "path": str(skillset.path),
            "sources": [],
            "skills": [],
            "problems": [],
        }
        rows.append(row)
        by_name[name] = row
        try:
            own = resolve_sources(skillset, cache_root, lock=lock_state, offline=offline)
        except SkillsetsError as exc:
            problems.append(str(exc))
            cast_row_problems(row).append(str(exc))
            failed.add(name)
            continue
        reports[name] = own
        source_rows = cast_source_rows(row)
        for report in own:
            source_rows.append(
                {
                    "locator": report.source.locator,
                    "skills": [skill.name for skill in report.skills],
                    "skipped": report.skipped,
                }
            )
        if not json_:
            print(f"skillset {name} (from {skillset.path}) — {len(own)} source(s)")
            _report_sources(own)
            for report in own:
                for skill in report.skills:
                    print(f"    {skill.name}")
    for name in sorted(loaded.skillsets):
        row = by_name[name]
        skills = _check_skillset(loaded, name, reports=reports, failed=failed, problems=problems, row=row, quiet=json_)
        if skills is not None:
            cast_row_skills(row).extend(skills)
    if json_:
        payload = {
            "ok": not problems,
            "config_files": [str(path) for path in loaded.files],
            "shadowed": [{"name": item.name, "path": str(item.path)} for item in loaded.shadowed],
            "skillsets": rows,
            "problems": list(dict.fromkeys(problems)),
        }
        print(json.dumps(payload, indent=2))
    if problems:
        if not json_:
            for problem in dict.fromkeys(problems):
                print(f"error: {problem}", file=sys.stderr)
        raise SystemExit(1)


def validate(
    *,
    config: args.ConfigOption = None,
    skillset: args.ValidateSkillsetOption = None,
    json_: args.JsonOption = False,
) -> None:
    """Check the declaration alone: no cache, no network.

    The schema of every table and the shape of the include graph are the
    loader's business — a bad one is refused before this runs. What is left is
    what the declaration alone can answer: a local source that leaves the
    repository, one that does not exist, and a skill name that two sources of
    one closure provide.
    """
    try:
        loaded = load_config(config_paths(config))
        names = [loaded.select(skillset).name] if skillset is not None else sorted(loaded.skillsets)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if not json_:
        _warn_shadowed(loaded)
    report = validator.validate(
        loaded,
        names,
        root=validator.repository_root(Path.cwd()),
        home=Path.home(),
    )
    if json_:
        payload = {
            "ok": report.ok,
            "config_files": [str(path) for path in loaded.files],
            "shadowed": [{"name": item.name, "path": str(item.path)} for item in loaded.shadowed],
            "skillsets": [
                {
                    "name": name,
                    "path": str(loaded.skillsets[name].path),
                    "sources": [
                        {
                            "locator": source.source.locator,
                            "skills": [skill.name for skill in source.skills],
                            "skipped": source.skipped,
                        }
                        for source in report.reports.get(name, ())
                    ],
                }
                for name in validator.members(loaded, names)
            ],
            "counts": dict(report.counts),
            "partial": sorted(report.partial),
            "findings": [{"skillset": finding.skillset, "message": finding.message} for finding in report.findings],
        }
        print(json.dumps(payload, indent=2))
        if report.findings:
            raise SystemExit(1)
        return
    print(f"{len(names)} skillset(s) from {len(loaded.files)} file(s)")
    for name in validator.members(loaded, names):
        declared = loaded.skillsets[name]
        print(f"skillset {name} (from {declared.path}) — {len(declared.sources)} source(s)")
        for source in report.reports[name]:
            if source.skipped is not None:
                print(f"  skipped {source.source.locator}: {source.skipped}", file=sys.stderr)
            else:
                print(f"  {source.source.locator}: {len(source.skills)} skills")
    for name in names:
        count = report.counts.get(name, 0)
        if name in report.partial:
            print(f"skillset {name} — {count} skills found (not every source could be read)")
        else:
            print(f"skillset {name} — {count} skills")
    if report.findings:
        for finding in report.findings:
            print(f"error: {finding.message}", file=sys.stderr)
        raise SystemExit(1)


def create_skillset(
    skillset: str,
    *,
    source: args.ManageSourceOption = None,
    include: args.ManageIncludeOption = None,
    title: args.TitleOption = "",
    description: args.DescriptionOption = "",
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    ref: args.SourceRefOption = None,
    optional: args.SourceOptionalOption = False,
    kind: args.SourceKindOption = "skills",
    select: args.SelectOption = None,
    exclude: args.ExcludeOption = None,
    omit: args.OmitOption = None,
    frontmatter: args.FrontmatterOption = None,
    frontmatter_remove: args.FrontmatterRemoveOption = None,
    patches: args.PatchOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Create a skillset in the project (default) or user/global scope.

    Without --file the table goes to the closest applicable file: the closest
    project file that already declares skillsets, a project's
    ``skillsets.local.toml`` when it declares none yet, or the user layer's
    ``config.toml`` for --scope user. The source options describe every
    --source given.
    """
    try:
        sources = [
            _managed_source(
                entry,
                ref=ref,
                optional=optional,
                kind=kind,
                select=select,
                exclude=exclude,
                omit=omit,
                frontmatter=frontmatter,
                frontmatter_remove=frontmatter_remove,
                patches=patches,
            )
            for entry in source or ()
        ]
        change = manage.Manager().create_skillset(
            skillset,
            sources=sources,
            include=include or (),
            title=title or "",
            description=description or "",
            scope=scope,
            file=file,
            dry_run=dry_run,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"created skillset {skillset!r} in {change.path}",
        would=f"would create skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )
    if not dry_run:
        print(f"serve it with: skillsets-mcp serve --skillset {skillset}")


def edit_skillset(
    skillset: str,
    *,
    title: args.TitleOption = None,
    description: args.DescriptionOption = None,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Set a skillset's title and/or description; an empty string removes the key."""
    try:
        change = manage.Manager().edit_skillset(skillset, title=title, description=description, scope=scope, file=file, dry_run=dry_run)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"updated skillset {skillset!r} in {change.path}",
        would=f"would update skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )


def delete_skillset(
    skillset: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Delete a skillset's table from the file that defines it."""
    try:
        change = manage.Manager().delete_skillset(skillset, scope=scope, file=file, dry_run=dry_run)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"deleted skillset {skillset!r} from {change.path}",
        would=f"would delete skillset {skillset!r} from {change.path}",
        dry_run=dry_run,
    )


def add_source(
    skillset: str,
    source: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    ref: args.SourceRefOption = None,
    optional: args.SourceOptionalOption = False,
    kind: args.SourceKindOption = "skills",
    select: args.SelectOption = None,
    exclude: args.ExcludeOption = None,
    omit: args.OmitOption = None,
    frontmatter: args.FrontmatterOption = None,
    frontmatter_remove: args.FrontmatterRemoveOption = None,
    patches: args.PatchOption = None,
    all_: args.AllOption = False,
    cache: args.CacheOption = None,
    offline: args.OfflineOption = False,
    dry_run: args.DryRunOption = False,
) -> None:
    """Add one source — or, with ``--all``, one source per discovered skill directory."""
    offline = is_offline(offline)
    try:
        if all_:
            if optional:
                raise ConfigError("--all cannot be combined with --optional")
            if kind != "skills":
                raise ConfigError("--all only applies to skill sources")
            if omit or frontmatter or frontmatter_remove or patches:
                raise ConfigError("--all cannot be combined with --omit, --frontmatter, --frontmatter-remove or --patch")
            change = manage.Manager().add_source(
                skillset,
                source,
                scope=scope,
                file=file,
                dry_run=dry_run,
                all_=True,
                ref=ref,
                select=select or (),
                exclude=exclude or (),
                cache_root=resolve_cache(cache),
                offline=offline,
            )
        else:
            change = manage.Manager().add_source(
                skillset,
                _managed_source(
                    source,
                    ref=ref,
                    optional=optional,
                    kind=kind,
                    select=select,
                    exclude=exclude,
                    omit=omit,
                    frontmatter=frontmatter,
                    frontmatter_remove=frontmatter_remove,
                    patches=patches,
                ),
                scope=scope,
                file=file,
                dry_run=dry_run,
            )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"updated skillset {skillset!r} in {change.path}",
        would=f"would update skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )


def remove_source(
    skillset: str,
    source: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    ref: args.SourceRefOption = None,
    optional: args.SourceOptionalOption = False,
    kind: args.SourceKindOption = "skills",
    select: args.SelectOption = None,
    exclude: args.ExcludeOption = None,
    omit: args.OmitOption = None,
    frontmatter: args.FrontmatterOption = None,
    frontmatter_remove: args.FrontmatterRemoveOption = None,
    patches: args.PatchOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Remove a source from a skillset, matched by locator, ref and options."""
    try:
        change = manage.Manager().remove_source(
            skillset,
            _managed_source(
                source,
                ref=ref,
                optional=optional,
                kind=kind,
                select=select,
                exclude=exclude,
                omit=omit,
                frontmatter=frontmatter,
                frontmatter_remove=frontmatter_remove,
                patches=patches,
            ),
            scope=scope,
            file=file,
            dry_run=dry_run,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"updated skillset {skillset!r} in {change.path}",
        would=f"would update skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )


def _managed_source(
    source: str,
    *,
    ref: str | None = None,
    optional: bool = False,
    kind: str = "skills",
    select: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
    omit: Sequence[str] | None = None,
    frontmatter: Sequence[str] | None = None,
    frontmatter_remove: Sequence[str] | None = None,
    patches: Sequence[str] | None = None,
) -> manage.SourceSpec:
    return manage.source_spec(
        source,
        ref=ref,
        optional=optional,
        kind=kind,
        select=select or (),
        exclude=exclude or (),
        omit=omit or (),
        frontmatter=manage.frontmatter_values(frontmatter or ()),
        frontmatter_remove=frontmatter_remove or (),
        patches=patches or (),
    )


def add_include(
    skillset: str,
    included: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Include another skillset in this one."""
    try:
        change = manage.Manager().add_include(skillset, included, scope=scope, file=file, dry_run=dry_run)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"updated skillset {skillset!r} in {change.path}",
        would=f"would update skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )


def remove_include(
    skillset: str,
    included: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
    dry_run: args.DryRunOption = False,
) -> None:
    """Stop including a skillset in this one."""
    try:
        change = manage.Manager().remove_include(skillset, included, scope=scope, file=file, dry_run=dry_run)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _show_change(
        change,
        done=f"updated skillset {skillset!r} in {change.path}",
        would=f"would update skillset {skillset!r} in {change.path}",
        dry_run=dry_run,
    )


def trust_add(entry: str, *, path: args.TrustPathOption = False) -> None:
    """Allow a git locator pattern or local path root under --trusted-only."""
    try:
        trustlist.add_trust(entry, path=path)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    kind = "path root" if path else "git pattern"
    print(f"trusted {kind} {entry!r}")


def trust_remove(entry: str, *, path: args.TrustPathOption = False) -> None:
    """Remove an entry from the user trust list."""
    try:
        trustlist.remove_trust(entry, path=path)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    kind = "path root" if path else "git pattern"
    print(f"removed trusted {kind} {entry!r}")


def trust_list() -> None:
    """List the user trust list."""
    try:
        policy = trustlist.read_trust()
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(policy.path or trustlist.trust_path())
    if not policy.git and not policy.paths:
        print("no trusted sources")
        return
    for pattern in policy.git:
        print(f"  git  {pattern}")
    for root in policy.paths:
        print(f"  path {root}")


def link(
    *,
    config: args.ConfigOption = None,
    skillset: args.SkillsetOption = None,
    dirs: args.DirOption = None,
    global_: args.GlobalOption = False,
    prune: args.PruneOption = False,
    copy: args.CopyOption = False,
    symlink: args.SymlinkOption = False,
    strict: args.StrictOption = False,
    cache: args.CacheOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
) -> None:
    """Link or copy a skillset's skills into agent-native skill directories."""
    try:
        results = linking.link(
            config,
            skillset=skillset,
            dirs=dirs or (),
            global_=global_,
            prune=prune,
            copy=copy,
            symlink=symlink,
            strict=strict,
            cache_root=cache,
            lock=lock,
            locked=locked,
            offline=offline,
            trusted_only=trusted_only,
        )
    except SkillsetsError as exc:
        raise _fail(exc)
    for result in results:
        print(
            f"{result.target}: {len(result.linked)} linked, {len(result.replaced)} replaced, "
            f"{len(result.unchanged)} unchanged, {len(result.pruned)} pruned ({result.mode})"
        )
        for name in result.linked:
            print(f"  linked {name}")
        for name in result.replaced:
            print(f"  replaced {name}")
        for name in result.pruned:
            print(f"  pruned {name}")
        for name, reason in result.conflicts:
            print(f"warning: skipped {name}: {reason}", file=sys.stderr)


def _show_change(change: manage.Change, *, done: str, would: str, dry_run: bool) -> None:
    """Print the outcome, or for a dry run the one-line summary and unified diff."""
    if dry_run:
        print(would)
        diff = change.diff()
        if diff:
            print(diff, end="")
        return
    print(done)


def _check_skillset(
    loaded: Config,
    name: str,
    *,
    reports: dict[str, list[SourceReport]],
    failed: set[str],
    problems: list[str],
    row: dict[str, object],
    quiet: bool,
) -> list[str] | None:
    """Merge the closure of one skillset; every included skillset contributes once."""
    if name in failed:
        return None
    expanded = expand_skillsets(loaded.skillsets, [name])
    broken = [item.name for item in expanded if item.name in failed]
    if broken:
        problem = f"skillset {name!r} cannot be resolved: {', '.join(broken)} failed"
        problems.append(problem)
        cast_row_problems(row).append(problem)
        return None
    try:
        skills = merge_reports([report for item in expanded for report in reports[item.name]])
    except SkillsetsError as exc:
        problems.append(str(exc))
        cast_row_problems(row).append(str(exc))
        return None
    if not skills:
        problem = f"skillset {name!r} resolved to 0 skills"
        problems.append(problem)
        cast_row_problems(row).append(problem)
        return None
    if not quiet:
        print(f"skillset {name} — {len(skills)} skills")
    return list(skills)


def cast_source_rows(row: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], row["sources"])


def cast_row_problems(row: dict[str, object]) -> list[str]:
    return cast(list[str], row["problems"])


def cast_row_skills(row: dict[str, object]) -> list[str]:
    return cast(list[str], row["skills"])


def _report_sources(reports: list[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"  skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)
        else:
            print(f"  {report.source.locator}: {len(report.skills)} skills")


def discover(
    source: str,
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    offline: args.OfflineOption = False,
    optional: args.SourceOptionalOption = False,
    ref: args.SourceRefOption = None,
    kind: args.SourceKindOption = "skills",
    select: args.SelectOption = None,
    exclude: args.ExcludeOption = None,
    all_: args.AllOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    json_: args.JsonOption = False,
) -> None:
    """List the skills or skillsets a source offers without declaring it."""
    offline = is_offline(offline)
    try:
        cache_root = resolve_cache(cache)
        lock_state = _lock_state(cache_root, lock, locked)
        trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
        loaded = _optional_config(config, cache_root, lock_state=lock_state, offline=offline, trust=trust)
        spec = manage.source_spec(
            source,
            ref=ref,
            optional=optional,
            kind=kind,
            select=select or (),
            exclude=exclude or (),
        )
        parsed = parse_source(
            spec,
            where="discover",
            backends=loaded.backends if loaded else None,
            default_kind=kind,
        )
        if all_ and parsed.kind != "skills":
            raise ConfigError("--all only applies to skill sources")
        if trust is not None:
            roots = trustlist.allowed_roots([path for path in (loaded.files if loaded else ()) if isinstance(path, Path)])
            trustlist.require_source(parsed, policy=trust, extra_roots=roots)
        result = discovery.inspect_source(parsed, cache_root, all_=all_, lock=lock_state, offline=offline)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if json_:
        print(json.dumps(_discover_payload(result), indent=2))
        return
    for locator, reason in result.skipped:
        print(f"skipped {locator}: {reason}", file=sys.stderr)
    if result.root is None:
        return
    if parsed.kind == "skillsets":
        print(f"{result.root} — {len(result.skillsets)} skillset(s) from {len(result.config_files)} file(s)")
        for item in result.skillsets:
            print(f"  {item.name} — {item.title or item.name}")
            if item.description:
                print(f"    {item.description}")
            if item.include:
                print(f"    include: {', '.join(item.include)}")
            print(f"    skillsets: {', '.join(item.skillsets)}")
        return
    print(f"{result.root} — {len(result.skills)} skill(s)")
    for item in result.skills:
        first = item.description.splitlines()[0] if item.description else "(no description)"
        print(f"  {item.name:32} {item.path:32} {first[:96]}")


def sync(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    frozen: args.FrozenOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    json_: args.JsonOption = False,
) -> None:
    """Clone or update every git source of the configuration."""
    offline = is_offline(offline)
    try:
        cache_root = resolve_cache(cache)
        lock_path = resolve_lock(cache_root, lock)
        required = is_locked(locked)
        entries = config_entries(config)
        remote = [entry for entry in entries if isinstance(entry, GitSource)]
        trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
        roots = trustlist.allowed_roots([entry for entry in entries if isinstance(entry, Path)])
        if trust is not None:
            for entry in remote:
                trustlist.require_source(entry, policy=trust, extra_roots=roots)
        if frozen or required:
            if not lock_path.exists():
                raise ConfigError(f"lock file {lock_path} does not exist — run skillsets-mcp sync")
            lock_state: LockState | None = LockState(entries=read_lock(cache_root, path=lock_path), locked=True, path=lock_path)
            if remote and not offline:
                sync_sources(remote, cache_root, lock_path=lock_path, frozen=frozen, locked=required)
        else:
            lock_state = None
            if not offline:
                for source in remote:
                    materialise(source, source_dir(cache_root, source))
        loaded = load_config(config_files(entries, cache_root, lock=lock_state, offline=offline))
        sources = _configuration_sources(
            loaded,
            cache_root,
            lock_path=lock_path,
            frozen=frozen,
            locked=required,
            lock_state=lock_state,
            offline=offline,
            trust=trust,
            roots=roots,
        )
        result = sync_sources(
            [*remote, *sources],
            cache_root,
            lock_path=lock_path,
            frozen=frozen,
            locked=required,
            offline=offline,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if json_:
        payload = {
            "commits": dict(result.commits),
            "skipped": [{"locator": locator, "reason": reason} for locator, reason in result.skipped],
            "lock": str(result.lock) if result.lock is not None else None,
        }
        print(json.dumps(payload, indent=2))
        return
    for locator, commit in result.commits.items():
        print(f"synced {locator} at {commit[:12]}")
    for locator, reason in result.skipped:
        print(f"skipped optional {locator}: {reason}", file=sys.stderr)
    if result.lock is not None:
        print(f"lock: {result.lock}")
    elif not result.commits:
        print("nothing to sync — only local sources")


def _configuration_sources(
    loaded: Config,
    cache_root: Path,
    *,
    lock_path: Path | None = None,
    frozen: bool = False,
    locked: bool = False,
    lock_state: LockState | None = None,
    offline: bool = False,
    trust: trustlist.TrustPolicy | None = None,
    roots: Sequence[Path] = (),
) -> list[SkillSource]:
    """Every source reachable from the configuration, descending into remote skillsets."""
    collected: list[SkillSource] = []
    queue: list[tuple[Path | None, SkillSource]] = [(skillset.base, source) for skillset in loaded.skillsets.values() for source in skillset.sources]
    seen: set[tuple[str, str]] = set()
    while queue:
        base, source = queue.pop(0)
        if trust is not None:
            trustlist.require_source(source, policy=trust, base=base, extra_roots=roots)
        collected.append(source)
        if source.kind != "skillsets":
            continue
        key = (source.locator, str(base))
        if key in seen:
            continue
        seen.add(key)
        if isinstance(source, GitSource):
            if locked or (frozen and offline):
                state = lock_state or _lock_state(cache_root, lock_path, True)
                problem = state.problem(source, cache_root)
                if problem is not None:
                    if source.optional:
                        continue
                    raise SyncError(f"source {source.locator!r} {problem}")
            elif frozen:
                result = sync_sources([source], cache_root, lock_path=lock_path, frozen=True)
                if source.locator not in result.commits:
                    continue
            elif offline:
                if not (source_dir(cache_root, source) / ".git").is_dir():
                    if source.optional:
                        continue
                    raise SyncError(f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online")
            else:
                try:
                    materialise(source, source_dir(cache_root, source))
                except SyncError:
                    if source.optional:
                        continue
                    raise
        files = declaration_files(source, cache_root, base=base)
        if not files:
            if source.optional:
                continue
            raise CatalogError(f"source {source.locator!r} has no skillsets configuration")
        remote = load_config(files)
        for skillset in remote.skillsets.values():
            for nested in skillset.sources:
                queue.append((skillset.base, nested))
    return collected


def install(
    repo: str,
    *,
    to: args.InstallTarget = None,
    pin: args.PinOption = "commit",
    ref: args.RefOption = None,
    force: args.ForceOption = False,
    skillset: args.SkillsetOption = None,
    namespace: args.NamespaceOption = None,
    list_: args.ListOption = False,
    fallback: args.FallbackOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    json_: args.JsonOption = False,
) -> None:
    """Install the skillsets a repository declares into the discovery directory.

    Installing every skillset is the default, so there is no ``--all`` flag: pass
    ``--skillset`` to install a subset instead.
    """
    if json_ and not list_:
        raise _fail(ConfigError("--json only applies to --list — pass them together"))
    offline = is_offline(offline)
    try:
        trust = _install_trust(repo, trusted_only)
        if offline and not Path(repo).expanduser().is_dir():
            raise ConfigError("offline: install cannot fetch a remote repository — use a local checkout or install when online")
        found = installer.probe(repo, ref=ref, fallback=fallback)
        cache_root = resolve_cache(None)
        if trust is not None:
            local_repo = Path(repo).expanduser()
            extra = [local_repo] if local_repo.is_dir() else []
            roots = trustlist.allowed_roots([*found.config_files, *extra])
            _enforce_trust_tree(found.config, cache_root, trust, extra_roots=roots, files=found.config_files)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    try:
        if list_:
            try:
                payload = _listing(found, cache_root=cache_root) if json_ else None
                listed = None if json_ else installer.describe(found, cache_root=cache_root)
            except SkillsetsError as exc:
                raise _fail(exc) from exc
            if payload is not None:
                print(json.dumps(payload, indent=2))
            else:
                print(f"{found.label} — {len(found.config.skillsets)} skillset(s) from {len(found.config_files)} file(s)")
                for line in listed or ():
                    print(f"  {line}")
            return
        try:
            target, names, changed, repinned = installer.install(
                repo,
                to=to,
                pin=pin,
                ref=ref,
                force=force,
                skillset=skillset,
                namespace=namespace,
                fallback=fallback,
            )
        except SkillsetsError as exc:
            raise _fail(exc) from exc
        verb = "installed" if changed else "unchanged"
        print(f"{verb} {len(names)} skillset(s) from {found.label} to {target}")
        if repinned:
            print("  re-pinned every source of those tables to the checkout that was just read")
            print("  (the other tables in the file, and any hand edit, kept their own pins)")
        for name in names:
            print(f"  {name}")
        written = load_config([target])
        for problem in _broken(written, names, cache_root=cache_root):
            print(f"warning: {problem}", file=sys.stderr)
        for line in _next_steps(written, target, names=names, cache_root=cache_root):
            print(line)
    finally:
        _release(found)


def _install_trust(repo: str, trusted_only: bool) -> trustlist.TrustPolicy | None:
    trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
    if trust is None:
        return None
    candidate = Path(repo).expanduser()
    if candidate.is_dir():
        trustlist.require_source(
            LocalSource(path=candidate, locator=str(candidate), kind="skillsets"),
            policy=trust,
        )
    else:
        parsed = parse_source(repo, where="install", default_kind="skillsets")
        if isinstance(parsed, GitSource):
            trustlist.require_source(parsed, policy=trust)
    return trust


def _release(found: installer.Probe) -> None:
    """Remove the temporary checkout a URL probe owns; a local probe owns nothing.

    The CLI probes once for ``--list`` and for the next-step hints, while
    ``install()`` probes again for its own write, so both sides clean up their own.
    """
    if found.temporary is not None:
        shutil.rmtree(found.temporary, ignore_errors=True)


def _listing(found: installer.Probe, *, cache_root: Path) -> dict[str, object]:
    """The machine-readable form of ``install --list``."""
    rows: list[dict[str, object]] = []
    installer.installable(found)
    for item in found.config.skillsets.values():
        expanded = expand_skillsets(found.config.skillsets, [item.name])
        error = _reason(found.config, item.name, cache_root=cache_root)
        count = None if error is not None else _count(found.config, item.name, cache_root=cache_root)
        rows.append(
            {
                "name": item.name,
                "title": item.title,
                "description": item.description,
                "skillsets": [skillset.name for skillset in expanded],
                "skills": count,
                "resolved": error is None,
                "error": error,
            }
        )
    return {
        "repository": found.label,
        "declared": len(found.config.skillsets),
        "config_files": [str(path) for path in found.config_files],
        "skillsets": rows,
    }


def _count(config: Config, name: str, *, cache_root: Path) -> int:
    """How many skills one resolvable skillset has."""
    return len(resolve_skillset(config, cache_root, name).skills)


def _next_steps(config: Config, target: Path, *, names: Sequence[str], cache_root: Path) -> list[str]:
    """The commands that make an installed file usable.

    ``config`` is the file that was just written, not the repository it came from: the
    write pins every source to a commit, so the hints must describe the pinned sources.
    """
    entry_points = [name for name in names if name in config.roots] or list(names)
    choose = len(config.roots) != 1
    selector = f" --skillset {entry_points[0]}" if choose else ""
    outside = not _discovered(target)
    lines: list[str] = []
    if _needs_sync(config, names, cache_root=cache_root):
        config_option = f" --config {target}" if outside else ""
        lines.append(f"sync sources: skillsets-mcp sync{config_option}")
    config_option = f" --config {target}" if outside else ""
    lines.append(f"serve with: skillsets-mcp serve{selector}{config_option}")
    lines.append(f"paste into your MCP client: {_servers(target, names=entry_points, choose=choose)}")
    return lines


def _servers(target: Path, *, names: Sequence[str], choose: bool) -> str:
    """The ``mcpServers`` fragment a host needs, one entry per installed entry point.

    ``--config`` is always spelled out here, unlike the shell hint: the fragment is
    pasted into a client whose working directory and home are unknown to us. The key is
    the table name the file carries, which already names the repository it came from.
    """
    servers = {}
    for name in names:
        serve = ["uvx", "skillsets-mcp", "serve"]
        if choose:
            serve += ["--skillset", name]
        serve += ["--config", str(target)]
        servers[name] = {"command": serve[0], "args": serve[1:]}
    return json.dumps({"mcpServers": servers}, indent=2)


def serve(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    skillset: args.SkillsetOption = None,
    lock: args.LockOption = None,
    locked: args.LockedOption = False,
    offline: args.OfflineOption = False,
    trusted_only: args.TrustedOnlyOption = False,
    transport: args.Transport = "stdio",
    host: args.Host = "127.0.0.1",
    port: args.Port = 8000,
) -> None:
    """Serve one skillset over stdio or http."""
    offline = is_offline(offline)
    try:
        cache_root = resolve_cache(cache)
        lock_state = _lock_state(cache_root, lock, locked)
        trust = trustlist.read_trust() if trustlist.is_trusted_only(trusted_only) else None
        loaded = _bootstrap(config, cache_root, skillset, lock_state=lock_state, offline=offline, trust=trust)
        resolution = resolve_skillset(loaded, cache_root, skillset, lock=lock_state, offline=offline)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _warn_shadowed(loaded)
    _report_skipped(resolution.sources)
    served = resolution.skillset.name
    mcp = build_server(
        resolution.skillset,
        resolution.skills,
        manager=manage.Manager(),
        reload=lambda: list(
            resolve_skillset(
                _bootstrap(config, cache_root, served, lock_state=lock_state, offline=offline, trust=trust),
                cache_root,
                served,
                lock=lock_state,
                offline=offline,
            ).skills
        ),
    )
    print(f"serving {len(resolution.skills)} skills for skillset {resolution.skillset.name} over {transport}", file=sys.stderr)
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="http", host=host, port=port)


def _lock_state(cache_root: Path, lock: Path | None, locked: bool) -> LockState:
    """Read the selected lock file; locked mode or an explicit ``--lock`` requires it to exist."""
    path = resolve_lock(cache_root, lock)
    required = is_locked(locked)
    if not path.exists():
        if required or lock is not None:
            raise ConfigError(f"lock file {path} does not exist — run skillsets-mcp sync")
        return LockState(entries={}, locked=False, path=path)
    return LockState(entries=read_lock(cache_root, path=path), locked=required, path=path)


def _optional_config(
    config: args.ConfigOption,
    cache_root: Path,
    *,
    lock_state: LockState,
    offline: bool,
    trust: trustlist.TrustPolicy | None,
) -> Config | None:
    """Load the configuration only when one is selected or discovered."""
    if config is None and not os.environ.get("SKILLSETS_CONFIG") and not declaration.scope_files(Path.cwd(), Path.home()):
        return None
    entries = config_entries(config)
    roots = trustlist.allowed_roots([entry for entry in entries if isinstance(entry, Path)])
    for entry in entries:
        if isinstance(entry, GitSource):
            if trust is not None:
                trustlist.require_source(entry, policy=trust, extra_roots=roots)
            ensure_cached(entry, source_dir(cache_root, entry), lock_state=lock_state, offline=offline)
    return load_config(config_files(entries, cache_root, lock=lock_state, offline=offline))


def _bootstrap(
    config: args.ConfigOption,
    cache_root: Path,
    skillset: str | None,
    *,
    lock_state: LockState | None = None,
    offline: bool = False,
    trust: trustlist.TrustPolicy | None = None,
) -> Config:
    """Load the configuration, cloning the checkouts the chosen skillset needs and the cache lacks.

    ``serve`` and ``catalog`` are the entry points a host starts first, so an empty
    cache must not need a manual ``sync`` beforehand. Only a missing checkout is
    cloned: an existing one is never fetched or updated here, so a synced machine
    starts without network access. ``sync`` stays the command that moves pins and
    writes ``skills.lock.toml``.
    """
    entries = config_entries(config)
    roots = trustlist.allowed_roots([entry for entry in entries if isinstance(entry, Path)])
    for entry in entries:
        if isinstance(entry, GitSource):
            if trust is not None:
                trustlist.require_source(entry, policy=trust, extra_roots=roots)
            ensure_cached(entry, source_dir(cache_root, entry), lock_state=lock_state, offline=offline)
    loaded = load_config(config_files(entries, cache_root, lock=lock_state, offline=offline))
    _ensure_closure(loaded, cache_root, skillset, lock_state=lock_state, offline=offline, trust=trust, roots=roots)
    return loaded


def _ensure_closure(
    loaded: Config,
    cache_root: Path,
    skillset: str | None,
    *,
    lock_state: LockState | None = None,
    offline: bool = False,
    trust: trustlist.TrustPolicy | None = None,
    roots: Sequence[Path] = (),
) -> None:
    """Clone every repository the chosen skillset reads that the cache does not hold."""
    name = loaded.select(skillset).name
    for item in expand_skillsets(loaded.skillsets, [name]):
        for source in item.sources:
            _ensure_source(item, source, cache_root, stack=(), lock_state=lock_state, offline=offline, trust=trust, roots=roots)


def _ensure_source(
    skillset: Skillset,
    source: SkillSource,
    cache_root: Path,
    *,
    stack: tuple[str, ...],
    lock_state: LockState | None = None,
    offline: bool = False,
    trust: trustlist.TrustPolicy | None = None,
    roots: Sequence[Path] = (),
) -> None:
    """Clone ``source`` when it is missing, then descend into a remote declaration it names.

    A declaration that cannot be read — circular, broken, or naming no skillset —
    is left to the resolver, which reports it with the right message; this pass
    only fills the cache so there is something to read.
    """
    if trust is not None:
        trustlist.require_source(source, policy=trust, base=skillset.base, extra_roots=roots)
    if isinstance(source, GitSource):
        if lock_state is not None and lock_state.problem(source, cache_root) is not None:
            return
        ensure_cached(source, source_dir(cache_root, source), lock_state=lock_state, offline=offline)
    if source.kind != "skillsets" or source.locator in stack:
        return
    files = declaration_files(source, cache_root, base=skillset.base)
    if not files:
        return
    try:
        remote = load_config(files)
    except ConfigError:
        return
    selected = [name for name in sorted(remote.skillsets) if is_selected(name, source.select, source.exclude)]
    for item in expand_skillsets(remote.skillsets, selected):
        for nested in item.sources:
            _ensure_source(
                item,
                nested,
                cache_root,
                stack=(*stack, source.locator),
                lock_state=lock_state,
                offline=offline,
                trust=trust,
                roots=roots,
            )


def _enforce_trust_tree(
    loaded: Config,
    cache_root: Path,
    trust: trustlist.TrustPolicy,
    *,
    extra_roots: Sequence[Path] = (),
    files: Sequence[Path] = (),
) -> None:
    """Refuse any source reachable from ``loaded`` that the trust policy does not allow."""
    roots = (*extra_roots, *trustlist.allowed_roots(files or loaded.files))
    seen: set[tuple[str, str]] = set()

    def walk(config: Config) -> None:
        for skillset in config.skillsets.values():
            for source in skillset.sources:
                trustlist.require_source(source, policy=trust, base=skillset.base, extra_roots=roots)
                if source.kind != "skillsets":
                    continue
                key = (source.locator, str(skillset.base))
                if key in seen:
                    continue
                seen.add(key)
                remote_files = declaration_files(source, cache_root, base=skillset.base)
                if not remote_files:
                    continue
                try:
                    remote = load_config(remote_files)
                except ConfigError:
                    continue
                walk(remote)

    walk(loaded)


def _needs_sync(config: Config, names: Sequence[str], *, cache_root: Path) -> bool:
    """Whether any installed skillset is only waiting for ``sync``."""
    return any(_unresolved_by_sync(config, name, cache_root=cache_root) for name in names)


def _unresolved_by_sync(config: Config, name: str, *, cache_root: Path) -> bool:
    """Whether ``sync`` is what one skillset needs, as opposed to a real defect."""
    reason = _reason(config, name, cache_root=cache_root)
    return reason is not None and _SYNC in reason


def _broken(config: Config, names: Sequence[str], *, cache_root: Path) -> list[str]:
    """The installed skillsets that cannot resolve and whose cause ``sync`` will not fix.

    A written table that only waits for ``sync`` is expected: the checkout was never
    read. A duplicate skill name or an escaping source is not, and ``serve`` will keep
    failing no matter how often ``sync`` runs, so the write says so instead of leaving
    the next command to report it.
    """
    lines: list[str] = []
    for name in names:
        reason = _reason(config, name, cache_root=cache_root)
        if reason is not None and _SYNC not in reason:
            lines.append(f"skillset {name!r} was installed but does not resolve: {reason}")
    return lines


def _reason(config: Config, name: str, *, cache_root: Path) -> str | None:
    """Why one skillset does not resolve, or ``None`` when it does."""
    try:
        resolve_skillset(config, cache_root, name)
    except SkillsetsError as exc:
        return str(exc)
    return None


def _discovered(target: Path) -> bool:
    """Whether ``target`` is one of the files the discovery hierarchy reads."""
    resolved = target.resolve()
    return any(path.resolve() == resolved for path in declaration.scope_files(Path.cwd(), Path.home()))


def _warn_shadowed(loaded: Config) -> None:
    """Report the definitions a closer file shadowed; they resolve to nothing."""
    for shadowed in loaded.shadowed:
        print(
            f"warning: skillset {shadowed.name!r} from {shadowed.path} is shadowed by a closer definition",
            file=sys.stderr,
        )


def _report_skipped(reports: Sequence[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)


def _discover_payload(result: discovery.Discovery) -> dict[str, object]:
    payload: dict[str, object] = {
        "source": result.source.locator,
        "kind": result.source.kind,
        "root": str(result.root) if result.root is not None else None,
        "skipped": [{"locator": locator, "reason": reason} for locator, reason in result.skipped],
    }
    if result.source.kind == "skillsets":
        payload["config_files"] = [str(path) for path in result.config_files]
        payload["skillsets"] = [
            {
                "name": item.name,
                "title": item.title,
                "description": item.description,
                "include": list(item.include),
                "skillsets": list(item.skillsets),
            }
            for item in result.skillsets
        ]
    else:
        payload["skills"] = [{"name": item.name, "description": item.description, "path": item.path} for item in result.skills]
    return payload


def _fail(exc: Exception) -> SystemExit:
    print(f"error: {exc}", file=sys.stderr)
    return SystemExit(1)
