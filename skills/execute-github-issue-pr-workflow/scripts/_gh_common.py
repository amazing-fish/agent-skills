#!/usr/bin/env python3
"""Shared GitHub/Git CLI and validation helpers for workflow scripts."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_HEX_RE = re.compile(r"^[0-9a-fA-F]{40}$")


class CommandError(RuntimeError):
    """Raised when a subprocess invocation exits non-zero or times out."""

    def __init__(
        self,
        returncode: int,
        stderr: str,
        cmd: list[str] | tuple[str, ...],
        stdout: str = "",
    ) -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout
        self.cmd = tuple(cmd)
        detail = stderr.strip() or stdout.strip() or f"exit status {returncode}"
        super().__init__(f"Command {list(self.cmd)!r} failed ({returncode}): {detail}")


def validate_repo_slug(repo: str) -> tuple[str, str]:
    """Validate and split an ``owner/repo`` slug."""
    cleaned = repo.strip()
    if not REPO_SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid GitHub repository slug: {repo!r}")
    owner, name = cleaned.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError(f"Invalid GitHub repository slug segments: {repo!r}")
    return owner, name


def validate_sha(sha: str, label: str = "sha") -> str:
    """Validate a full 40-character hexadecimal Git commit SHA."""
    cleaned = sha.strip()
    if not SHA_HEX_RE.match(cleaned):
        raise ValueError(f"{label} must be a full 40-character hex SHA, got {sha!r}")
    return cleaned.lower()


def parse_iso_utc(value: str | None, *, field_name: str = "timestamp") -> datetime | None:
    """Parse an ISO-8601 timestamp with timezone info and normalize to UTC."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 datetime: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone: {value!r}")
    return parsed.astimezone(timezone.utc)


def run_cmd(
    args: list[str],
    *,
    cwd: str | Path | None = None,
    check: bool = True,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess with shell=False and explicit timeout."""
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandError(
            124,
            f"Command timed out after {timeout}s",
            args,
            stdout=exc.stdout if isinstance(exc.stdout, str) else "",
        ) from exc
    if check and proc.returncode != 0:
        raise CommandError(proc.returncode, proc.stderr, args, stdout=proc.stdout)
    return proc


def gh_json(
    args: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: int = 60,
) -> Any:
    """Execute ``gh <args>`` and parse stdout as JSON."""
    proc = run_cmd(["gh", *args], cwd=cwd, check=True, timeout=timeout)
    raw = proc.stdout.strip()
    if not raw:
        return None
    return json.loads(raw)


def flatten_slurped_pages(data: Any) -> list[Any]:
    """Flatten output produced by ``gh api --paginate --slurp``."""
    if data is None:
        return []
    if not isinstance(data, list):
        return [data]
    flattened: list[Any] = []
    for page in data:
        if isinstance(page, list):
            flattened.extend(page)
        else:
            flattened.append(page)
    return flattened


def gh_api_paginated(
    endpoint: str,
    *,
    cwd: str | Path | None = None,
    timeout: int = 60,
) -> list[Any]:
    """Call ``gh api --paginate --slurp`` and flatten page arrays safely."""
    data = gh_json(["api", "--paginate", "--slurp", endpoint], cwd=cwd, timeout=timeout)
    return flatten_slurped_pages(data)


def resolve_repo_from_cwd(cwd: str | Path | None = None) -> str:
    """Resolve ``owner/repo`` from the local git checkout via ``gh repo view``."""
    payload = gh_json(["repo", "view", "--json", "nameWithOwner"], cwd=cwd)
    if not isinstance(payload, dict) or not payload.get("nameWithOwner"):
        raise ValueError("Unable to resolve GitHub repository from current working directory")
    owner, name = validate_repo_slug(str(payload["nameWithOwner"]))
    return f"{owner}/{name}"


def commit_url(repo: str, sha: str) -> str:
    """Build a canonical clickable GitHub commit URL."""
    owner, name = validate_repo_slug(repo)
    normalized_sha = validate_sha(sha, "sha")
    return f"https://github.com/{owner}/{name}/commit/{normalized_sha}"


def pr_url(repo: str, pr_number: int) -> str:
    """Build a canonical clickable GitHub pull request URL."""
    if type(pr_number) is not int or pr_number <= 0:
        raise ValueError(f"pr_number must be a positive integer, got {pr_number!r}")
    owner, name = validate_repo_slug(repo)
    return f"https://github.com/{owner}/{name}/pull/{pr_number}"


def emit_json(payload: dict[str, Any]) -> None:
    """Print deterministic JSON to stdout."""
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
