"""Where a project declares its skillsets.

`install` reads a checkout, plain discovery reads the working directory. Both
ask this module which files make up the declaration, so a project sees one
configuration of itself — the same skillsets, in the same order, whichever
surface looks.

The order, closest first, and it is the same for both surfaces:

1. the files `pyproject.toml` advertises through `[tool.skillsets] configs` —
   the explicit override; when a project states its intent, that is the whole
   declaration
2. the `skillsets/` directory — a project's own directory of skillsets, one
   file per skillset
3. the project files of the hierarchy — `skillsets.toml` and
   `.config/skillsets.toml`, each with its machine-local variants
   (`.skillsets.local.toml`, `skillsets.local.toml`, `.skillsets.toml`)
4. the project configuration directory — `.config/skillsets/config.toml` and
   its `conf.d/*.toml` drop-ins
5. the user layer — `~/.config/skillsets/`

Every file is read, not just the first one that exists: a project that keeps
skillsets in a directory and in a single file gets one merged view, not two. A
skillset a closer file already defined is shadowed — the closer definition wins
and the other is reported by `check`. That is the rule the hierarchy itself
applies, so the order above is the only rule there is.

Machine-local variants (`name.local.toml`, `.name.toml`, `.name.local.toml`) are
one machine's edits. Plain discovery reads them, `install` refuses to publish
them.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from config_hierarchy import Hierarchy

from skillsets_mcp.errors import ConfigError

#: The hierarchy both surfaces read.
HIERARCHY = Hierarchy.for_app(
    "skillsets",
    system_root=None,
    search_parents=False,
    use_xdg=False,
)

#: The directory a project splits its skillsets across.
DIRECTORY = "skillsets"

#: The spellings a project may use, in the order they are read.
SPELLINGS = (
    "pyproject.toml ([tool.skillsets] configs)",
    "skillsets/*.toml",
    "skillsets.toml",
    ".config/skillsets.toml",
    ".config/skillsets/config.toml",
    ".config/skillsets/conf.d/*.toml",
)

#: The three spellings of a local variant, weakest first.
_LOCAL_SUFFIX = ".local.toml"


def scope_files(root: Path, home: Path, *, include_local: bool = True) -> list[Path]:
    """Everything plain discovery reads: the project declaration, then the user layer."""
    project = project_files(root, include_local=include_local)
    user = [path for path in _user_files(root, home) if path not in project]
    return [*project, *user]


def source_files(
    root: Path,
    *,
    subdir: str | None,
    from_root: bool,
    conventional: str = DIRECTORY,
    include_local: bool = False,
) -> tuple[Path, ...]:
    """The declaration files inside one repository checkout.

    Without an explicit subdirectory this is the repository's own declaration
    (`project_files`). An explicit subdirectory resolves below the conventional
    directory when it exists (or the repository root otherwise); ``from_root``
    always resolves below the repository root. A file is read alone; a directory
    contributes its non-local ``*.toml`` files.
    """
    if root.is_file():
        return (root,)
    if subdir is None and not from_root:
        return project_files(root, include_local=include_local)
    base = root if from_root or not (root / conventional).is_dir() else root / conventional
    target = base / subdir if subdir else base
    if target.is_file():
        return (target,)
    if not target.is_dir():
        return ()
    files = [path for path in target.glob("*.toml") if path.is_file()]
    if not include_local:
        files = [path for path in files if not is_local(path)]
    return tuple(sorted(files, key=_order))


def project_files(root: Path, *, include_local: bool) -> tuple[Path, ...]:
    """The files a project declares its skillsets in, in the order they are read.

    This is what `install` reads from a checkout, and what plain discovery
    reads from the working directory before the user layer.
    """
    advertised = advertised_files(root)
    if advertised is not None:
        return advertised
    directory = directory_files(root, include_local=include_local)
    files = _project_scope(root, include_local=include_local)
    return (*directory, *files)


def advertised_files(root: Path) -> tuple[Path, ...] | None:
    """The files `pyproject.toml` advertises, or `None` when it advertises none.

    The explicit override: a project that states its intent names the exact
    files, and both surfaces read exactly those.
    """
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{pyproject}: {exc}") from exc
    table = data.get("tool", {}).get("skillsets")
    if table is None:
        return None
    configs = table.get("configs") if isinstance(table, dict) else None
    if configs is None:
        # No 'configs' means this project does not advertise its configuration here,
        # so the search continues instead of failing on metadata a host project carries.
        return None
    if not isinstance(configs, list) or not all(isinstance(entry, str) for entry in configs):
        raise ConfigError(f"{pyproject}: [tool.skillsets] needs a list of paths in 'configs'")
    files = tuple(root / entry for entry in configs)
    _contained(pyproject, root, files)
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise ConfigError(f"{pyproject}: [tool.skillsets] names missing file(s): {', '.join(missing)}")
    local = [str(path) for path in files if is_local(path)]
    if local:
        raise ConfigError(
            f"{pyproject}: [tool.skillsets] names machine-local file(s): {', '.join(local)}"
            " — a published configuration must not point at one machine's overrides",
        )
    return files


def directory_files(root: Path, *, include_local: bool) -> tuple[Path, ...]:
    """The files of the `skillsets/` directory, in the order they are read.

    A local variant comes before the shared file it overrides, so
    `20-x.local.toml` wins over `20-x.toml` the way it does everywhere else in
    the hierarchy.
    """
    directory = root / DIRECTORY
    if not directory.is_dir():
        return ()
    files = [path for path in directory.glob("*.toml") if path.is_file()]
    if not include_local:
        files = [path for path in files if not is_local(path)]
    return tuple(sorted(files, key=_order))


def is_local(path: Path) -> bool:
    """Whether a file is one machine's edit rather than part of a declaration.

    A shared `name.toml` is outranked by `name.local.toml`, `.name.toml` and
    `.name.local.toml` — the hierarchy's own three spellings.
    """
    return path.name.startswith(".") or path.name.endswith(_LOCAL_SUFFIX)


def _order(path: Path) -> tuple[str, int, str]:
    """A local variant before the shared file it overrides, then by name."""
    name = path.name
    local = name.endswith(_LOCAL_SUFFIX)
    base = name[: -len(_LOCAL_SUFFIX)] if local else name
    return (base, 0 if local else 1, name)


def _project_scope(root: Path, *, include_local: bool) -> list[Path]:
    """The hierarchy's project scope, closest first.

    `home=root` keeps the user layer out of the way: only the project's own
    files are wanted here.
    """
    files: list[Path] = []
    for location in HIERARCHY.locations(cwd=root, home=root):
        if location.scope != "project" or not location.path.is_file():
            continue
        if not include_local and location.local:
            continue
        files.append(location.path)
    return files


def _user_files(root: Path, home: Path) -> list[Path]:
    """The user layer: `~/.config/skillsets/` and its drop-ins."""
    files: list[Path] = []
    for location in HIERARCHY.locations(cwd=root, home=home):
        if location.scope != "user" or not location.path.is_file():
            continue
        files.append(location.path)
    return files


def _contained(pyproject: Path, root: Path, files: tuple[Path, ...]) -> None:
    """Refuse a `configs` entry that leaves the project.

    The probe reads what a project advertises, so an entry like `../elsewhere.toml`
    would make the tool read a file the checkout does not own. Sources are checked the
    same way when they are rendered; this is the earlier, cheaper check.
    """
    base = root.resolve()
    for path in files:
        if not path.resolve().is_relative_to(base):
            raise ConfigError(
                f"{pyproject}: [tool.skillsets] names {path} outside the repository — an installable configuration may only use paths inside it",
            )
