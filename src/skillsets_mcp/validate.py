"""Check a declaration without resolving it: no cache, no network.

`check` resolves the sources of a skillset against the cache, so it needs a
machine that has synced them and it says nothing about the *declaration* itself.
A repository that publishes skillsets has to be able to check its own
declaration — in CI, without a checkout of anything.

The schema of a table and the shape of the include graph are the loader's
business: `config.load_config` refuses an unknown key, an unknown include, the
same include twice and a cycle before this module sees the configuration. What
is left is what only the declaration can answer:

- a local source that leaves the repository it is published from
- a local source that does not exist
- a skill name that two sources of one closure provide

A git source cannot be read without a checkout, so it is reported as not
checked — the declaration is still checked around it.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from skillsets_mcp import git
from skillsets_mcp.catalog import SourceReport, discover_skills, expand_skillsets, filter_skills, merge_reports
from skillsets_mcp.config import HIERARCHY, Config, Skillset
from skillsets_mcp.errors import CatalogError
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource

#: What a git source is reported as: it cannot be read without a checkout.
_NEEDS_CACHE = "not checked without a cache — run skillsets-mcp check after a sync"


@dataclass(frozen=True)
class Finding:
    """One problem with the declaration."""

    skillset: str
    message: str


@dataclass(frozen=True)
class Report:
    """What the declaration declares, and what is wrong with it."""

    #: The problems, in the order they were found.
    findings: tuple[Finding, ...] = ()
    #: What every checked skillset's own sources produced.
    reports: Mapping[str, tuple[SourceReport, ...]] = field(default_factory=dict)
    #: How many skills every checked closure holds, as far as it could be read.
    counts: Mapping[str, int] = field(default_factory=dict)
    #: The closures that are not complete, because a source could not be read.
    partial: frozenset[str] = frozenset()

    @property
    def ok(self) -> bool:
        """Whether the declaration holds no problem at all."""
        return not self.findings


@dataclass(frozen=True)
class _Checked:
    """What one source produced, and what is wrong with it."""

    report: SourceReport
    finding: str | None = None


def validate(config: Config, names: Sequence[str], *, root: Path, home: Path) -> Report:
    """Check the closure of every name in ``names``.

    ``root`` is the repository the declaration is published from and ``home``
    the home directory of the user layer; each declaration file is checked
    against the one that owns it.
    """
    findings: list[Finding] = []
    reports: dict[str, tuple[SourceReport, ...]] = {}
    for name in members(config, names):
        skillset = config.skillsets[name]
        found: list[SourceReport] = []
        for source in skillset.sources:
            checked = _check_source(skillset, source, root=root, home=home)
            found.append(checked.report)
            if checked.finding is not None:
                findings.append(Finding(skillset=name, message=checked.finding))
        reports[name] = tuple(found)
    counts, partial = _closures(config, names, reports, findings)
    return Report(findings=tuple(findings), reports=reports, counts=counts, partial=frozenset(partial))


def members(config: Config, names: Sequence[str]) -> list[str]:
    """The skillsets the closures of ``names`` reach, in the order they are read."""
    reached: list[str] = []
    for name in names:
        for item in expand_skillsets(config.skillsets, [name]):
            if item.name not in reached:
                reached.append(item.name)
    return reached


def repository_root(path: Path) -> Path:
    """The repository the declaration is published from; ``path`` itself when there is none."""
    found = git.repo_root(path)
    return found if found is not None else path


def _check_source(skillset: Skillset, source: SkillSource, *, root: Path, home: Path) -> _Checked:
    """Check one source of one skillset, without fetching anything."""
    anchor = _anchor(skillset.path, root, home)
    escaped = _escaped_patch(skillset, source, anchor, root)
    if escaped is not None:
        message = f"source {source.locator!r}: patch {escaped!r} is outside {anchor} — only paths inside it may be used"
        return _skipped(skillset, source, f"outside {anchor}", message)
    if isinstance(source, GitSource):
        return _skipped(skillset, source, _NEEDS_CACHE)
    if source.kind == "skillsets":
        return _skipped(skillset, source, "not checked by validate")
    return _check_local_source(skillset, source, root=root, anchor=anchor)


def _escaped_patch(skillset: Skillset, source: SkillSource, anchor: Path, root: Path) -> str | None:
    """The first patch outside ``anchor``, or ``None`` when every patch is inside it."""
    for patch in source.patches:
        patch_path = Path(patch).expanduser()
        if not patch_path.is_absolute():
            patch_path = (skillset.base or root) / patch_path
        if not patch_path.resolve().is_relative_to(anchor):
            return patch
    return None


def _check_local_source(skillset: Skillset, source: LocalSource, *, root: Path, anchor: Path) -> _Checked:
    path = _resolve(source, skillset, root)
    if not path.is_relative_to(anchor):
        message = f"source {source.locator!r} is outside {anchor} — only paths inside it may be used"
        return _skipped(skillset, source, f"outside {anchor}", message)
    if not path.is_dir():
        missing = f"does not exist: {path}"
        return _skipped(skillset, source, missing, None if source.optional else f"source {source.locator!r} {missing}")
    try:
        with tempfile.TemporaryDirectory(prefix="skillsets-validate-") as temporary:
            skills = tuple(
                filter_skills(
                    discover_skills(path, source=source, cache_root=Path(temporary), base=skillset.base),
                    source,
                )
            )
    except CatalogError as exc:
        message = str(exc)
        finding = None if source.optional else (message if message.startswith("source ") else f"source {source.locator!r}: {message}")
        return _Checked(
            report=SourceReport(skillset=skillset.name, source=source, root=path, skipped=message),
            finding=finding,
        )
    return _Checked(report=SourceReport(skillset=skillset.name, source=source, root=path, skills=skills))


def _skipped(skillset: Skillset, source: SkillSource, skipped: str, finding: str | None = None) -> _Checked:
    return _Checked(
        report=SourceReport(skillset=skillset.name, source=source, root=None, skipped=skipped),
        finding=finding,
    )


def _closures(
    config: Config,
    names: Sequence[str],
    reports: Mapping[str, tuple[SourceReport, ...]],
    findings: list[Finding],
) -> tuple[dict[str, int], set[str]]:
    """Check every closure: a skill name may be provided only once."""
    counts: dict[str, int] = {}
    partial: set[str] = set()
    for name in names:
        expanded = expand_skillsets(config.skillsets, [name])
        own = [report for item in expanded for report in reports[item.name]]
        readable = [report for report in own if report.skipped is None]
        found = [skill.name for report in readable for skill in report.skills]
        counts[name] = len(set(found))
        try:
            merge_reports(readable)
        except CatalogError as exc:
            findings.append(Finding(skillset=name, message=str(exc)))
            continue
        if len(readable) != len(own):
            partial.add(name)
        elif not found:
            findings.append(Finding(skillset=name, message=f"skillset {name!r} resolved to 0 skills"))
    return counts, partial


def _resolve(source: LocalSource, skillset: Skillset, root: Path) -> Path:
    """The directory a local source names, resolved against the file that declared it."""
    path = source.path.expanduser()
    if not path.is_absolute():
        path = (skillset.base or root) / path
    return path.resolve()


def _anchor(path: Path | None, root: Path, home: Path) -> Path:
    """The directory the sources of one declaration file have to stay inside.

    A published declaration stays inside the project that publishes it: the
    working tree of the repository the file lives in, or the project the
    working directory names when there is no repository. The user layer — the
    one directory under the home directory that holds this machine's own
    configuration — is nobody's publication, so it may reach anywhere under
    home.
    """
    if path is None:
        return root.resolve()
    resolved = path.resolve()
    if resolved.is_relative_to(_user_layer(root, home)):
        return home.resolve()
    project = root.resolve()
    if resolved.is_relative_to(project):
        return project
    repository = git.repo_root(resolved.parent)
    if repository is not None:
        return repository
    return resolved.parent


def _user_layer(root: Path, home: Path) -> Path:
    """The directory the user layer lives in."""
    location = HIERARCHY.writable_location("user", cwd=root, home=home)
    if location is None:
        return home.resolve()
    return location.parent
