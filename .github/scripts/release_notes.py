#!/usr/bin/env python3
"""Write the GitHub release notes from the commits since the previous tag.

The notes are written by OpenRouter (model openrouter/free by default) from
the commit log. When no API key is configured, or the request fails, the
script falls back to a plain commit list so a release never breaks.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "openrouter/free"
DEFAULT_REPOSITORY = "jr2804/skillsets-mcp"
MAX_COMMITS = 200
MAX_BODY = 600
MAX_PROMPT = 30_000

SYSTEM_PROMPT = """You write GitHub release notes for skillsets-mcp, a Python MCP
server that serves named sets of agent skills ("skillsets") over the Model
Context Protocol.

Rules:
- Use only the commits you are given. Never invent changes, links, authors or
  issue numbers.
- Write GitHub Markdown. Start with "## What's changed" and use level-3
  sections (### Features, ### Fixes, ### Documentation, ### Internal).
  Omit empty sections.
- One concise, user-facing bullet per change; merge commits that describe the
  same change. Put the short commit hash in parentheses at the end.
- Keep purely internal work (tests, CI, refactors, docs chores) in a short
  "### Internal" section or leave it out.
- No title, no preamble, no conclusion, no code fences."""


class NotesError(RuntimeError):
    """The model call failed."""


GIT = shutil.which("git") or "git"


def git(*args: str) -> str:
    result = subprocess.run(
        [GIT, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return result.stdout


def previous_tag(tag: str) -> str | None:
    try:
        return git("describe", "--tags", "--abbrev=0", f"{tag}^").strip() or None
    except subprocess.CalledProcessError:
        return None


def read_commits(base: str | None, tag: str) -> list[tuple[str, str, str]]:
    revision = f"{base}..{tag}" if base else tag
    raw = git(
        "log",
        "--no-merges",
        "--max-count",
        str(MAX_COMMITS),
        "--format=%h%x1f%s%x1f%b%x1e",
        revision,
    )
    commits: list[tuple[str, str, str]] = []
    for raw_record in raw.split("\x1e"):
        record = raw_record.strip("\n")
        if not record:
            continue
        sha, _, rest = record.partition("\x1f")
        subject, _, body = rest.partition("\x1f")
        commits.append((sha.strip(), subject.strip(), body.strip()[:MAX_BODY]))
    return commits


def user_prompt(tag: str, base: str | None, commits: list[tuple[str, str, str]]) -> str:
    lines = [
        f"Version: {tag}",
        f"Previous tag: {base or 'none (first release)'}",
        "",
        "Commits:",
    ]
    for sha, subject, body in commits:
        lines.append(f"- {sha} {subject}")
        if body:
            lines.extend(f"  {line}" for line in body.splitlines() if line.strip())
    text = "\n".join(lines)
    return text[:MAX_PROMPT]


def post(model: str, system: str, user: str, key: str) -> str:
    payload = {
        "model": model,
        "temperature": 0.3,
        "max_tokens": 900,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": f"https://github.com/{DEFAULT_REPOSITORY}",
            "X-Title": "skillsets-mcp release notes",
        },
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        body = json.load(response)
    choices = body.get("choices") or []
    content = choices[0].get("message", {}).get("content") if choices else None
    if not isinstance(content, str) or not content.strip():
        raise NotesError("the model returned an empty answer")
    return content.strip()


def ask(model: str, system: str, user: str, key: str) -> str:
    for attempt in (1, 2):
        try:
            return post(model, system, user, key)
        except urllib.error.HTTPError as exc:
            if exc.code in {429, 500, 502, 503, 504} and attempt == 1:
                time.sleep(5)
                continue
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise NotesError(f"HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise NotesError(str(exc)) from exc
    raise NotesError("the model call failed")


def clean(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\n", "", text)
    text = re.sub(r"\n```$", "", text)
    return text.strip()


def fallback(commits: list[tuple[str, str, str]]) -> str:
    lines = ["## What's changed", "", "### Internal"]
    lines.extend(f"- {subject} ({sha})" for sha, subject, _ in commits)
    return "\n".join(lines)


def changelog(base: str | None, tag: str, repository: str) -> str:
    if base:
        return f"**Full Changelog**: https://github.com/{repository}/compare/{base}...{tag}"
    return f"**Release**: https://github.com/{repository}/releases/tag/{tag}"


def warn(message: str) -> None:
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
    print(f"{prefix}{message}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="the release tag")
    parser.add_argument("--output", default="release-notes.md")
    parser.add_argument("--model", default=os.environ.get("RELEASE_NOTES_MODEL", DEFAULT_MODEL))
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY))
    args = parser.parse_args()

    base = previous_tag(args.tag)
    commits = read_commits(base, args.tag)
    if not commits:
        warn("no commits found for the release; writing a minimal note")

    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key and commits:
        try:
            notes = clean(ask(args.model, SYSTEM_PROMPT, user_prompt(args.tag, base, commits), key))
        except NotesError as exc:
            warn(f"release notes model failed ({exc}); using the commit list")
            notes = fallback(commits)
    else:
        if commits:
            warn("OPENROUTER_API_KEY is not set; using the commit list")
        notes = fallback(commits) if commits else "## What's changed\n\nNo user-facing changes."

    body = f"{notes}\n\n{changelog(base, args.tag, args.repository)}\n"
    Path(args.output).write_text(body, encoding="utf-8")
    print(f"wrote {args.output} ({len(commits)} commits, base {base or 'none'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
