"""Install a skillset configuration from a repository.

A repository that wants to be installable keeps its configuration in the first
place `skillsets-mcp` looks:

- `[tool.skillsets] configs = [...]` in `pyproject.toml`
- `skillsets/*.toml`
- `skillsets.toml`
- `.config/skillsets/config.toml` (plus `conf.d/*.toml`)

`install` probes that order, renders the selected skillsets into one
self-contained file with every source pinned, and writes it to the discovery
directory — so a user never has to edit TOML by hand.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # noqa: S404
import tempfile
import tomllib
from contextlib import chdir
from dataclasses import dataclass
from pathlib import Path

from skillsets_mcp.catalog import expand_groups, resolve_skillset
from skillsets_mcp.config import Config, Group, Skillset, load_config
from skillsets_mcp.errors import ConfigError, SkillsetsError
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource, parse_source

MARKER = "# Installed by skillsets-mcp"
CONFIG_FILES = (
    "pyproject.toml",
    "skillsets/*.toml",
    "skillsets.toml",
    ".config/skillsets/config.toml",
    ".config/skillsets/conf.d/*.toml",
)
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class Probe:
    """A repository that was inspected for a configuration."""

    root: Path
    owner: str | None
    name: str
    url: str | None
    commit: str | None
    config_files: tuple[Path, ...]
    config: Config

    @property
    def label(self) -> str:
        return f"{self.owner}/{self.name}" if self.owner else self.name


def probe(repo: str, *, ref: str | None = None) -> Probe:
    """Find and load the configuration a repository advertises."""
    local = Path(repo).expanduser()
    if local.is_dir():
        root = local.resolve()
        url = _git(root, "remote", "get-url", "origin")
        owner, name = _identity(url, root) if url is not None else (None, root.name)
        commit = _git(root, "rev-parse", "HEAD")
        return _load(root, owner, name, url, commit)
    source = parse_source(repo, where="install")
    if not isinstance(source, GitSource):
        raise ConfigError(f"install needs a repository, not the local path {repo!r}")
    if ref is not None and source.ref is not None:
        raise ConfigError(f"{repo!r} names a ref twice")
    clone = _clone(source.url, ref if ref is not None else source.ref)
    owner, name = _identity(source.url, clone)
    return _load(clone, owner, name, source.url, _git(clone, "rev-parse", "HEAD"))


def install(
    repo: str,
    *,
    to: Path | None = None,
    pin: str = "commit",
    ref: str | None = None,
    force: bool = False,
    skillset: str | None = None,
) -> tuple[Path, tuple[str, ...], bool]:
    """Install the configuration of ``repo``; return the target and skillset names."""
    found = probe(repo, ref=ref)
    selected = (found.config.select(skillset),) if skillset is not None else found.config.skillsets
    names = tuple(item.name for item in selected)
    target = to or _default_target(found)
    if target.is_dir():
        target = target / _file_name(found)
    text = render(found, selected, pin=pin, ref=ref)
    if target.exists():
        existing = target.read_text(encoding="utf-8")
        if existing == text:
            return target, names, False
        if not existing.startswith(MARKER) and not force:
            raise ConfigError(f"{target} exists and was not installed by skillsets-mcp — pass --force")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target, names, True


def describe(found: Probe, *, cache_root: Path) -> list[str]:
    """One line per declared skillset, for ``install --list``."""
    lines = []
    with chdir(found.root):
        for item in found.config.skillsets:
            groups = expand_groups(found.config.groups, item.groups or tuple(found.config.groups))
            try:
                count = f"{len(resolve_skillset(found.config, cache_root, item.name).skills)} skills"
            except SkillsetsError:
                count = "unresolved — run sync"
            lines.append(f"{item.name} — {item.title} ({count}, {len(groups)} group(s))")
    return lines


def render(
    found: Probe,
    selected: tuple[Skillset, ...],
    *,
    pin: str,
    ref: str | None = None,
) -> str:
    """Render the selected skillsets as one self-contained TOML file."""
    prefix = _prefix(found)
    ordered: list[Group] = []
    seen: set[str] = set()
    for item in selected:
        for group in expand_groups(found.config.groups, item.groups or tuple(found.config.groups)):
            if group.name not in seen:
                seen.add(group.name)
                ordered.append(group)
    pinned = _pin(found, pin=pin, ref=ref)
    lines = [
        f"{MARKER} from {found.label}@{found.commit or 'unversioned'}.",
        "# Remove this file, or run install --force, to replace it.",
        "",
    ]
    for group in ordered:
        lines.extend(_render_group(group, prefix=prefix, found=found, pin=pinned))
    for item in selected:
        lines.extend(_render_skillset(item, prefix=prefix))
    return "\n".join(lines) + "\n"


def _load(root: Path, owner: str | None, name: str, url: str | None, commit: str | None) -> Probe:
    files = _probe_files(root)
    if not files:
        expected = ", ".join(CONFIG_FILES)
        raise ConfigError(f"{root} does not advertise a skillsets configuration — looked for {expected}")
    with chdir(root):
        config = load_config(files)
    return Probe(root=root, owner=owner, name=name, url=url, commit=commit, config_files=files, config=config)


def _probe_files(root: Path) -> tuple[Path, ...]:
    for pattern in CONFIG_FILES:
        if pattern == "pyproject.toml":
            files = _pyproject_configs(root)
            if files:
                return files
            continue
        matches = sorted(root.glob(pattern))
        if matches:
            return tuple(matches)
    return ()


def _pyproject_configs(root: Path) -> tuple[Path, ...]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return ()
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{pyproject}: {exc}") from exc
    table = data.get("tool", {}).get("skillsets")
    if table is None:
        return ()
    configs = table.get("configs") if isinstance(table, dict) else None
    if not isinstance(configs, list) or not all(isinstance(entry, str) for entry in configs):
        raise ConfigError(f"{pyproject}: [tool.skillsets] needs a list of paths in 'configs'")
    files = tuple(root / entry for entry in configs)
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise ConfigError(f"{pyproject}: [tool.skillsets] names missing file(s): {', '.join(missing)}")
    return files


def _render_group(group: Group, *, prefix: str, found: Probe, pin: str | None) -> list[str]:
    name = prefix + group.name
    sources = ", ".join(_render_source(source, found=found, pin=pin) for source in group.sources)
    children = ", ".join(json.dumps(prefix + child) for child in group.groups)
    body = [f"[groups.{json.dumps(name)}]"]
    if sources:
        body.append(f"sources = [{sources}]")
    if children:
        body.append(f"groups = [{children}]")
    body.append("")
    return body


def _render_skillset(item: Skillset, *, prefix: str) -> list[str]:
    body = [f"[skillsets.{json.dumps(item.name)}]"]
    body.append(f"title = {json.dumps(item.title)}")
    if item.description:
        body.append(f"description = {json.dumps(item.description)}")
    body.append("groups = [" + ", ".join(json.dumps(prefix + child) for child in (item.groups or ())) + "]")
    body.append("")
    return body


def _render_source(source: SkillSource, *, found: Probe, pin: str | None) -> str:
    if isinstance(source, GitSource) and found.url is not None and _same_repo(source.url, found.url):
        subdir = f"/{source.subdir}" if source.subdir else ""
        locator = f"{found.label}{subdir}" + (f"@{pin}" if pin else "")
        return json.dumps(locator)
    if isinstance(source, LocalSource):
        resolved = source.path if source.path.is_absolute() else (found.root / source.path)
        resolved = resolved.resolve()
        if not resolved.is_relative_to(found.root) or found.url is None:
            raise ConfigError(
                f"source {source.locator!r} is outside the repository — "
                "an installable configuration may only use paths inside it"
            )
        subdir = resolved.relative_to(found.root).as_posix()
        locator = f"{found.label}/{subdir}" + (f"@{pin}" if pin else "")
        return json.dumps(locator)
    if source.optional or (isinstance(source, GitSource) and source.ref is not None):
        table = {"path": source.locator}
        if isinstance(source, GitSource) and source.ref is not None:
            table["ref"] = source.ref
        if source.optional:
            table["optional"] = True
        return "{ " + ", ".join(f"{key} = {json.dumps(value)}" for key, value in table.items()) + " }"
    return json.dumps(source.locator)


def _pin(found: Probe, *, pin: str, ref: str | None) -> str | None:
    if pin == "none":
        return None
    if pin == "tag":
        if ref is not None:
            return ref
        tag = _git(found.root, "describe", "--tags", "--exact-match")
        if tag is None:
            raise ConfigError("--pin tag needs the repository at a tag; pass --ref <tag>")
        return tag
    if pin != "commit":
        raise ConfigError(f"unknown pin {pin!r} — use commit, tag or none")
    return found.commit


def _default_target(found: Probe) -> Path:
    return Path.home() / ".config" / "skillsets" / "conf.d" / _file_name(found)


def _file_name(found: Probe) -> str:
    return _UNSAFE.sub("-", found.label.replace("/", "-")) + ".toml"


def _prefix(found: Probe) -> str:
    return _UNSAFE.sub("-", found.label.replace("/", "-")) + "-"


def _identity(url: str, root: Path) -> tuple[str | None, str]:
    parts = re.split(r"[/:]", url.rstrip("/"))
    name = parts[-1].removesuffix(".git") or root.name
    owner = parts[-2] if len(parts) >= 2 else None
    return owner, name


def _same_repo(left: str, right: str) -> bool:
    return left.rstrip("/").removesuffix(".git") == right.rstrip("/").removesuffix(".git")


def _clone(url: str, ref: str | None) -> Path:
    temporary = Path(tempfile.mkdtemp(prefix="skillsets-install-"))
    root = temporary / "repo"
    command = ["git", "clone", "--quiet", "--depth", "1"]
    if ref is not None:
        command += ["--branch", ref]
    command += [url, str(root)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603, S607
    except FileNotFoundError as exc:
        raise ConfigError("git is not installed or not on PATH") from exc
    if result.returncode != 0:
        shutil.rmtree(temporary, ignore_errors=True)
        raise ConfigError(f"cannot clone {url}: {result.stderr.strip()}")
    return root


def _git(root: Path, *args: str) -> str | None:
    if shutil.which("git") is None:
        return None
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)  # noqa: S603, S607
    return result.stdout.strip() if result.returncode == 0 else None
