"""Shape a source's skills before they are loaded: omit, patches and frontmatter.

Shaping never touches a synced checkout or a local source. It copies each skill
directory into a derived cache directory named by a digest of the skill's
contents and the source's shaping options, applies the transformations there
and returns those copies for FastMCP's ``Skill`` model to read.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from skillsets_mcp.cache import content_checksum
from skillsets_mcp.errors import CatalogError
from skillsets_mcp.sources import SkillSource, omit_matches

_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_WINDOWS_ABS = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class _PatchLine:
    kind: str
    text: str
    no_newline: bool = False


@dataclass(frozen=True)
class _Hunk:
    number: int
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[_PatchLine, ...]


@dataclass(frozen=True)
class _FilePatch:
    old: str | None
    new: str | None
    hunks: tuple[_Hunk, ...]


@dataclass(frozen=True)
class _ResolvedPatch:
    label: str
    path: Path
    text: str
    files: tuple[_FilePatch, ...]


def shape_skills(
    source: SkillSource,
    root: Path,
    skill_dirs: Sequence[Path],
    *,
    cache_root: Path,
    base: Path | None,
) -> list[Path]:
    """Return the derived copies of ``skill_dirs`` with ``source``'s shaping applied."""
    patches = _resolve_patches(source, base)
    file_lists = {directory: _skill_files(directory) for directory in skill_dirs}
    for pattern in source.omit:
        if not any(omit_matches(relative, pattern) for files in file_lists.values() for relative in files):
            raise CatalogError(f"source {source.locator!r}: omit pattern {pattern!r} matched no files")
    derived_root = cache_root / "derived"
    result: list[Path] = []
    for directory in skill_dirs:
        relative = directory.relative_to(root).as_posix()
        digest = _digest(directory, relative, source, patches)
        target = derived_root / digest / directory.name
        if target.is_dir():
            result.append(target)
            continue
        derived_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=derived_root))
        try:
            work = staging / directory.name
            shutil.copytree(directory, work, symlinks=True)
            _omit(work, source, file_lists[directory])
            _apply_patches(work, source, patches)
            if source.frontmatter or source.frontmatter_remove:
                _rewrite_frontmatter(work / "SKILL.md", source, directory.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            work.rename(target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        result.append(target)
    return result


def _skill_files(directory: Path) -> list[str]:
    return [path.relative_to(directory).as_posix() for path in sorted(directory.rglob("*")) if path.is_file()]


def _omit(directory: Path, source: SkillSource, files: Sequence[str]) -> None:
    for relative in files:
        if any(omit_matches(relative, pattern) for pattern in source.omit):
            (directory / relative).unlink()
    _prune(directory)


def _resolve_patches(source: SkillSource, base: Path | None) -> list[_ResolvedPatch]:
    root = base if base is not None else Path.cwd()
    resolved: list[_ResolvedPatch] = []
    for label in source.patches:
        path = Path(label).expanduser()
        if not path.is_absolute():
            path = root / path
        if not path.is_file():
            raise CatalogError(f"source {source.locator!r}: patch {label!r} does not exist: {path}")
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CatalogError(f"source {source.locator!r}: patch {label!r} is not UTF-8 text: {path}") from exc
        resolved.append(_ResolvedPatch(label, path, text, tuple(_parse_patch(source, label, text))))
    return resolved


def _parse_patch(source: SkillSource, label: str, text: str) -> list[_FilePatch]:
    lines = text.splitlines()
    patches: list[_FilePatch] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith(("Binary files ", "GIT binary patch")):
            raise _patch_error(source, label, "binary patches are not supported")
        if not line.startswith("--- "):
            index += 1
            continue
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise _patch_error(source, label, "missing +++ header")
        old = _patch_target(source, label, lines[index][4:])
        new = _patch_target(source, label, lines[index + 1][4:])
        if old is not None and new is not None and old != new:
            raise _patch_error(source, label, f"renaming {old!r} to {new!r} is not supported")
        if old is None and new is None:
            raise _patch_error(source, label, "both target headers are /dev/null")
        index += 2
        hunks: list[_Hunk] = []
        while index < len(lines) and lines[index].startswith("@@"):
            hunk, index = _parse_hunk(source, label, lines, index, len(hunks) + 1)
            hunks.append(hunk)
        if not hunks:
            raise _patch_error(source, label, "has no hunks")
        patches.append(_FilePatch(old, new, tuple(hunks)))
    if not patches:
        raise _patch_error(source, label, "contains no unified diff")
    return patches


def _patch_target(source: SkillSource, label: str, raw: str) -> str | None:
    value = raw.split("\t", 1)[0].strip()
    if value == "/dev/null":
        return None
    if value.startswith(("a/", "b/")):
        value = value[2:]
    parts = value.split("/")
    if not value or value.startswith("/") or "\\" in value or _WINDOWS_ABS.match(value) or any(part in {"", ".", ".."} for part in parts):
        raise _patch_error(source, label, f"invalid target path {value!r}")
    return value


def _parse_hunk(
    source: SkillSource,
    label: str,
    lines: Sequence[str],
    index: int,
    number: int,
) -> tuple[_Hunk, int]:
    match = _HUNK.match(lines[index])
    if match is None:
        raise _patch_error(source, label, f"invalid hunk header {lines[index]!r}")
    old_start = int(match[1])
    old_count = int(match[2] if match[2] is not None else "1")
    new_start = int(match[3])
    new_count = int(match[4] if match[4] is not None else "1")
    index += 1
    old_left, new_left = old_count, new_count
    body: list[_PatchLine] = []
    while old_left or new_left:
        if index >= len(lines):
            raise _patch_error(source, label, f"hunk {number} is truncated")
        raw = lines[index]
        if raw.startswith("\\"):
            _mark_no_newline(source, label, body)
            index += 1
            continue
        if raw == "":
            kind, text = " ", ""
        elif raw[0] in " +-":
            kind, text = raw[0], raw[1:]
        else:
            raise _patch_error(source, label, f"malformed hunk {number} line {raw!r}")
        if kind != "+":
            old_left -= 1
        if kind != "-":
            new_left -= 1
        if old_left < 0 or new_left < 0:
            raise _patch_error(source, label, f"hunk {number} line counts do not match its header")
        body.append(_PatchLine(kind, text))
        index += 1
    while index < len(lines) and lines[index].startswith("\\"):
        _mark_no_newline(source, label, body)
        index += 1
    return _Hunk(number, old_start, old_count, new_start, new_count, tuple(body)), index


def _mark_no_newline(source: SkillSource, label: str, body: list[_PatchLine]) -> None:
    if not body:
        raise _patch_error(source, label, "no-newline marker has no line")
    previous = body[-1]
    body[-1] = _PatchLine(previous.kind, previous.text, True)


def _apply_patches(work: Path, source: SkillSource, patches: Sequence[_ResolvedPatch]) -> None:
    for patch in patches:
        for file_patch in patch.files:
            _apply_file_patch(work, source, patch.label, file_patch)
        _prune(work)


def _prune(directory: Path) -> None:
    for path in sorted(directory.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def _apply_file_patch(work: Path, source: SkillSource, label: str, patch: _FilePatch) -> None:
    name = patch.new or patch.old or ""
    target = work / name
    if patch.old is None:
        if target.exists():
            raise _patch_error(source, label, f"target file {name!r} already exists")
        lines: list[tuple[str, str]] = []
    else:
        if not target.is_file():
            raise _patch_error(source, label, f"target file {name!r} does not exist")
        try:
            original = target.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _patch_error(source, label, f"target file {name!r} is not UTF-8 text") from exc
        lines = _split_lines(original)
    lines = _apply_hunks(source, label, name, patch.hunks, lines)
    if patch.new is None:
        target.unlink()
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes("".join(text + ending for text, ending in lines).encode("utf-8"))


def _split_lines(text: str) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = []
    for raw in text.splitlines(keepends=True):
        if raw.endswith("\r\n"):
            lines.append((raw[:-2], "\r\n"))
        elif raw.endswith("\n"):
            lines.append((raw[:-1], "\n"))
        else:
            lines.append((raw, ""))
    return lines


def _apply_hunks(
    source: SkillSource,
    label: str,
    name: str,
    hunks: Sequence[_Hunk],
    lines: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    offset = 0
    for hunk in hunks:
        old = [entry for entry in hunk.lines if entry.kind != "+"]
        if hunk.old_count == 0:
            position = hunk.old_start + offset
            if not 0 <= position <= len(lines):
                raise _patch_error(source, label, f"hunk {hunk.number} for {name!r} does not apply")
        else:
            wanted = [entry.text for entry in old]
            desired = hunk.old_start - 1 + offset
            if _matches_at(lines, wanted, desired):
                position = desired
            else:
                matches = [candidate for candidate in range(0, len(lines) - len(wanted) + 1) if _matches_at(lines, wanted, candidate)]
                if not matches:
                    raise _patch_error(source, label, f"hunk {hunk.number} for {name!r} does not apply")
                if len(matches) > 1:
                    spots = ", ".join(str(candidate + 1) for candidate in matches)
                    raise _patch_error(
                        source,
                        label,
                        f"hunk {hunk.number} for {name!r} matches more than one location (lines {spots})",
                    )
                position = matches[0]
        old_segment = lines[position : position + hunk.old_count]
        default_ending = "\r\n" if any(ending == "\r\n" for _, ending in lines) else "\n"
        replacement: list[tuple[str, str]] = []
        old_index = 0
        for entry in hunk.lines:
            if entry.kind == "-":
                old_index += 1
                continue
            if entry.kind == " ":
                ending = old_segment[old_index][1]
                old_index += 1
            else:
                ending = default_ending
            if entry.no_newline:
                ending = ""
            replacement.append((entry.text, ending))
        lines[position : position + hunk.old_count] = replacement
        offset += hunk.new_count - hunk.old_count
    return lines


def _patch_error(source: SkillSource, label: str, detail: str) -> CatalogError:
    return CatalogError(f"source {source.locator!r}: patch {label!r}: {detail}")


def _matches_at(lines: Sequence[tuple[str, str]], wanted: Sequence[str], position: int) -> bool:
    if position < 0 or position + len(wanted) > len(lines):
        return False
    return all(lines[position + index][0] == text for index, text in enumerate(wanted))


def _rewrite_frontmatter(path: Path, source: SkillSource, name: str) -> None:
    text = path.read_bytes().decode("utf-8")
    match = _FRONTMATTER.match(text)
    if match is None:
        raise CatalogError(f"source {source.locator!r}: skill {name!r} has no YAML frontmatter to reshape")
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise CatalogError(f"source {source.locator!r}: skill {name!r} has invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, Mapping):
        raise CatalogError(f"source {source.locator!r}: skill {name!r} frontmatter is not a mapping")
    merged = _merge(dict(data), source.frontmatter)
    for key in source.frontmatter_remove:
        merged.pop(key, None)
    header = yaml.safe_dump(merged, sort_keys=False, allow_unicode=True)
    path.write_bytes(f"---\n{header}---\n{text[match.end() :]}".encode())


def _merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = result.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            result[key] = _merge(current, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _digest(directory: Path, relative: str, source: SkillSource, patches: Sequence[_ResolvedPatch]) -> str:
    payload = {
        "skill": relative,
        "contents": content_checksum(directory),
        "omit": list(source.omit),
        "frontmatter": dict(source.frontmatter),
        "frontmatter_remove": list(source.frontmatter_remove),
        "patches": [hashlib.sha256(patch.text.encode("utf-8")).hexdigest() for patch in patches],
    }
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
