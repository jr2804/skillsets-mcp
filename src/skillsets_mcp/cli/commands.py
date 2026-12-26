"""The skillsets-mcp commands."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from skillsets_mcp import declaration, manage
from skillsets_mcp import install as installer
from skillsets_mcp import validate as validator
from skillsets_mcp.cache import resolve_cache, source_dir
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
from skillsets_mcp.sources import GitSource, SkillSource, is_selected
from skillsets_mcp.sync import ensure_cached, materialise, sync_sources

#: How every unsynced-source refusal ends; the one phrase ``sync`` can actually fix.
_SYNC = "run skillsets-mcp sync"


def catalog(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    skillset: args.SkillsetOption = None,
) -> None:
    """List the skills one skillset serves."""
    try:
        cache_root = resolve_cache(cache)
        loaded = _bootstrap(config, cache_root, skillset)
        resolution = resolve_skillset(loaded, cache_root, skillset)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _warn_shadowed(loaded)
    _report_skipped(resolution.sources)
    print(f"skillset {resolution.skillset.name} — {len(resolution.skills)} skills")
    for skill in resolution.skills:
        first_line = skill.description.splitlines()[0] if skill.description else "(no description)"
        print(f"  {skill.name:32} {first_line[:96]}")


def check(*, config: args.ConfigOption = None, cache: args.CacheOption = None) -> None:
    """Resolve every skillset, reporting drift."""
    try:
        cache_root = resolve_cache(cache)
        loaded = load_configuration(config, cache_root=cache_root)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _warn_shadowed(loaded)
    problems: list[str] = []
    print(f"{len(loaded.skillsets)} skillset(s) from {len(loaded.files)} file(s)")
    reports: dict[str, list[SourceReport]] = {}
    failed: set[str] = set()
    for name in sorted(loaded.skillsets):
        skillset = loaded.skillsets[name]
        try:
            own = resolve_sources(skillset, cache_root)
        except SkillsetsError as exc:
            problems.append(str(exc))
            failed.add(name)
            continue
        reports[name] = own
        print(f"skillset {name} (from {skillset.path}) — {len(own)} source(s)")
        _report_sources(own)
        for report in own:
            for skill in report.skills:
                print(f"    {skill.name}")
    for name in sorted(loaded.skillsets):
        _check_skillset(loaded, name, reports=reports, failed=failed, problems=problems)
    if problems:
        for problem in dict.fromkeys(problems):
            print(f"error: {problem}", file=sys.stderr)
        raise SystemExit(1)


def validate(
    *,
    config: args.ConfigOption = None,
    skillset: args.ValidateSkillsetOption = None,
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
    _warn_shadowed(loaded)
    report = validator.validate(
        loaded,
        names,
        root=validator.repository_root(Path.cwd()),
        home=Path.home(),
    )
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
) -> None:
    """Create a skillset in the project (default) or user/global scope.

    Without --file the table goes to the closest applicable file: the closest
    project file that already declares skillsets, a project's
    ``skillsets.local.toml`` when it declares none yet, or the user layer's
    ``config.toml`` for --scope user. --source/--ref/--optional/--kind/
    --select/--exclude describe every --source given.
    """
    sources = [
        manage.source_spec(
            entry,
            ref=ref,
            optional=optional,
            kind=kind,
            select=select or (),
            exclude=exclude or (),
        )
        for entry in source or ()
    ]
    try:
        path = manage.Manager().create_skillset(
            skillset,
            sources=sources,
            include=include or (),
            title=title or "",
            description=description or "",
            scope=scope,
            file=file,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"created skillset {skillset!r} in {path}")
    print(f"serve it with: skillsets-mcp serve --skillset {skillset}")


def edit_skillset(
    skillset: str,
    *,
    title: args.TitleOption = None,
    description: args.DescriptionOption = None,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
) -> None:
    """Set a skillset's title and/or description; an empty string removes the key."""
    try:
        path = manage.Manager().edit_skillset(skillset, title=title, description=description, scope=scope, file=file)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"updated skillset {skillset!r} in {path}")


def delete_skillset(
    skillset: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
) -> None:
    """Delete a skillset's table from the file that defines it."""
    try:
        path = manage.Manager().delete_skillset(skillset, scope=scope, file=file)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"deleted skillset {skillset!r} from {path}")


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
) -> None:
    """Add one source — a single skill, a directory, or a remote declaration — to a skillset."""
    try:
        path = manage.Manager().add_source(
            skillset,
            manage.source_spec(source, ref=ref, optional=optional, kind=kind, select=select or (), exclude=exclude or ()),
            scope=scope,
            file=file,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"updated skillset {skillset!r} in {path}")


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
) -> None:
    """Remove a source from a skillset, matched by locator, ref and options."""
    try:
        path = manage.Manager().remove_source(
            skillset,
            manage.source_spec(source, ref=ref, optional=optional, kind=kind, select=select or (), exclude=exclude or ()),
            scope=scope,
            file=file,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"updated skillset {skillset!r} in {path}")


def add_include(
    skillset: str,
    included: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
) -> None:
    """Include another skillset in this one."""
    try:
        path = manage.Manager().add_include(skillset, included, scope=scope, file=file)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"updated skillset {skillset!r} in {path}")


def remove_include(
    skillset: str,
    included: str,
    *,
    scope: args.ScopeOption = "project",
    file: args.FileOption = None,
) -> None:
    """Stop including a skillset in this one."""
    try:
        path = manage.Manager().remove_include(skillset, included, scope=scope, file=file)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    print(f"updated skillset {skillset!r} in {path}")


def _check_skillset(
    loaded: Config,
    name: str,
    *,
    reports: dict[str, list[SourceReport]],
    failed: set[str],
    problems: list[str],
) -> None:
    """Merge the closure of one skillset; every included skillset contributes once."""
    if name in failed:
        return
    expanded = expand_skillsets(loaded.skillsets, [name])
    broken = [item.name for item in expanded if item.name in failed]
    if broken:
        problems.append(f"skillset {name!r} cannot be resolved: {', '.join(broken)} failed")
        return
    try:
        skills = merge_reports([report for item in expanded for report in reports[item.name]])
    except SkillsetsError as exc:
        problems.append(str(exc))
        return
    if not skills:
        problems.append(f"skillset {name!r} resolved to 0 skills")
    else:
        print(f"skillset {name} — {len(skills)} skills")


def _report_sources(reports: list[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"  skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)
        else:
            print(f"  {report.source.locator}: {len(report.skills)} skills")


def sync(*, config: args.ConfigOption = None, cache: args.CacheOption = None) -> None:
    """Clone or update every git source of the configuration."""
    try:
        cache_root = resolve_cache(cache)
        entries = config_entries(config)
        remote = [entry for entry in entries if isinstance(entry, GitSource)]
        for source in remote:
            materialise(source, source_dir(cache_root, source))
        loaded = load_config(config_files(entries, cache_root))
        sources = _configuration_sources(loaded, cache_root)
        result = sync_sources([*remote, *sources], cache_root)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    for locator, commit in result.commits.items():
        print(f"synced {locator} at {commit[:12]}")
    for locator, reason in result.skipped:
        print(f"skipped optional {locator}: {reason}", file=sys.stderr)
    if result.lock is not None:
        print(f"lock: {result.lock}")
    elif not result.commits:
        print("nothing to sync — only local sources")


def _configuration_sources(loaded: Config, cache_root: Path) -> list[SkillSource]:
    """Every source reachable from the configuration, descending into remote skillsets."""
    collected: list[SkillSource] = []
    queue: list[tuple[Path | None, SkillSource]] = [(skillset.base, source) for skillset in loaded.skillsets.values() for source in skillset.sources]
    seen: set[tuple[str, str]] = set()
    while queue:
        base, source = queue.pop(0)
        collected.append(source)
        if source.kind != "skillsets":
            continue
        key = (source.locator, str(base))
        if key in seen:
            continue
        seen.add(key)
        if isinstance(source, GitSource):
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
    json_: args.JsonOption = False,
) -> None:
    """Install the skillsets a repository declares into the discovery directory.

    Installing every skillset is the default, so there is no ``--all`` flag: pass
    ``--skillset`` to install a subset instead.
    """
    if json_ and not list_:
        raise _fail(ConfigError("--json only applies to --list — pass them together"))
    try:
        found = installer.probe(repo, ref=ref)
        cache_root = resolve_cache(None)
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
    transport: args.Transport = "stdio",
    host: args.Host = "127.0.0.1",
    port: args.Port = 8000,
) -> None:
    """Serve one skillset over stdio or http."""
    try:
        cache_root = resolve_cache(cache)
        loaded = _bootstrap(config, cache_root, skillset)
        resolution = resolve_skillset(loaded, cache_root, skillset)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _warn_shadowed(loaded)
    _report_skipped(resolution.sources)
    served = resolution.skillset.name
    mcp = build_server(
        resolution.skillset,
        resolution.skills,
        manager=manage.Manager(),
        reload=lambda: list(resolve_skillset(_bootstrap(config, cache_root, served), cache_root, served).skills),
    )
    print(f"serving {len(resolution.skills)} skills for skillset {resolution.skillset.name} over {transport}", file=sys.stderr)
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="http", host=host, port=port)


def _bootstrap(config: args.ConfigOption, cache_root: Path, skillset: str | None) -> Config:
    """Load the configuration, cloning the checkouts the chosen skillset needs and the cache lacks.

    ``serve`` and ``catalog`` are the entry points a host starts first, so an empty
    cache must not need a manual ``sync`` beforehand. Only a missing checkout is
    cloned: an existing one is never fetched or updated here, so a synced machine
    starts without network access. ``sync`` stays the command that moves pins and
    writes ``skills.lock.toml``.
    """
    entries = config_entries(config)
    for entry in entries:
        if isinstance(entry, GitSource):
            ensure_cached(entry, source_dir(cache_root, entry))
    loaded = load_config(config_files(entries, cache_root))
    _ensure_closure(loaded, cache_root, skillset)
    return loaded


def _ensure_closure(loaded: Config, cache_root: Path, skillset: str | None) -> None:
    """Clone every repository the chosen skillset reads that the cache does not hold."""
    name = loaded.select(skillset).name
    for item in expand_skillsets(loaded.skillsets, [name]):
        for source in item.sources:
            _ensure_source(item, source, cache_root, stack=())


def _ensure_source(skillset: Skillset, source: SkillSource, cache_root: Path, *, stack: tuple[str, ...]) -> None:
    """Clone ``source`` when it is missing, then descend into a remote declaration it names.

    A declaration that cannot be read — circular, broken, or naming no skillset —
    is left to the resolver, which reports it with the right message; this pass
    only fills the cache so there is something to read.
    """
    if isinstance(source, GitSource):
        ensure_cached(source, source_dir(cache_root, source))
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
            _ensure_source(item, nested, cache_root, stack=(*stack, source.locator))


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


def _fail(exc: Exception) -> SystemExit:
    print(f"error: {exc}", file=sys.stderr)
    return SystemExit(1)
