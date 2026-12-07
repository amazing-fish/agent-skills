#!/usr/bin/env python3
"""Read-only probe for local git state, GitHub repo ownership, and Gemini setup."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _gh_common


INSTRUCTION_CANDIDATES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "README.md",
)
VALID_SECRET_STATUSES = frozenset({"configured", "missing", "unknown_no_permission"})


def build_repo_context(
    *,
    repo_root: str | Path,
    current_branch: str | None,
    head_sha: str | None,
    dirty_files: list[str],
    has_gemini_workflow_local: bool,
    has_gemini_prompt_local: bool,
    instruction_files: list[str],
    repo: str,
    viewer: str,
    default_branch: str,
    is_fork: bool,
    parent_repo: str | None,
    gemini_secret_status: str,
    open_prs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble and normalize the repository context payload (pure function)."""
    owner, name = _gh_common.validate_repo_slug(repo)
    viewer_clean = viewer.strip()
    if gemini_secret_status not in VALID_SECRET_STATUSES:
        raise ValueError(
            f"gemini_secret_status must be one of {sorted(VALID_SECRET_STATUSES)}, "
            f"got {gemini_secret_status!r}"
        )

    is_user_owned = bool(viewer_clean) and owner.lower() == viewer_clean.lower()
    ownership_mode = "user_owned" if is_user_owned else "external_upstream"
    bootstrap_required = is_user_owned and not has_gemini_workflow_local

    return {
        "repo": f"{owner}/{name}",
        "owner": owner,
        "viewer": viewer_clean,
        "is_user_owned": is_user_owned,
        "ownership_mode": ownership_mode,
        "default_branch": default_branch,
        "is_fork": bool(is_fork),
        "parent_repo": parent_repo,
        "repo_root": str(repo_root),
        "current_branch": current_branch,
        "head_sha": head_sha,
        "working_tree_clean": len(dirty_files) == 0,
        "dirty_files": list(dirty_files),
        "instruction_files": list(instruction_files),
        "has_gemini_workflow_local": bool(has_gemini_workflow_local),
        "has_gemini_prompt_local": bool(has_gemini_prompt_local),
        "bootstrap_required": bootstrap_required,
        "gemini_secret_status": gemini_secret_status,
        "open_prs": list(open_prs),
    }


def _extract_parent_repo(parent: Any) -> str | None:
    if not isinstance(parent, dict):
        return None
    if parent.get("nameWithOwner"):
        return str(parent["nameWithOwner"])
    owner_obj = parent.get("owner")
    owner_login = owner_obj.get("login") if isinstance(owner_obj, dict) else None
    repo_name = parent.get("name")
    if owner_login and repo_name:
        return f"{owner_login}/{repo_name}"
    return None


def inspect_repo_context(
    *,
    repo_dir: str | Path = ".",
    repo: str | None = None,
) -> dict[str, Any]:
    """Collect local git state and remote GitHub context without modifying state."""
    target_dir = Path(repo_dir).resolve()

    top_proc = _gh_common.run_cmd(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=target_dir,
        check=True,
    )
    repo_root = Path(top_proc.stdout.strip()).resolve()

    branch_proc = _gh_common.run_cmd(
        ["git", "branch", "--show-current"],
        cwd=repo_root,
        check=False,
    )
    current_branch = branch_proc.stdout.strip() or None if branch_proc.returncode == 0 else None

    head_proc = _gh_common.run_cmd(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        check=False,
    )
    head_sha = (
        _gh_common.validate_sha(head_proc.stdout.strip(), "head_sha")
        if head_proc.returncode == 0 and head_proc.stdout.strip()
        else None
    )

    status_proc = _gh_common.run_cmd(
        ["git", "status", "--porcelain"],
        cwd=repo_root,
        check=True,
    )
    dirty_files = [line for line in status_proc.stdout.splitlines() if line.strip()]

    has_gemini_workflow_local = (
        repo_root / ".github" / "workflows" / "gemini-review.yml"
    ).is_file()
    has_gemini_prompt_local = (
        repo_root / ".gemini" / "commands" / "repo-pr-review.toml"
    ).is_file()
    instruction_files = [
        rel for rel in INSTRUCTION_CANDIDATES if (repo_root / rel).is_file()
    ]

    if repo:
        owner, name = _gh_common.validate_repo_slug(repo)
        resolved_repo = f"{owner}/{name}"
    else:
        resolved_repo = _gh_common.resolve_repo_from_cwd(repo_root)

    repo_meta = _gh_common.gh_json(
        [
            "repo",
            "view",
            resolved_repo,
            "--json",
            "nameWithOwner,owner,defaultBranchRef,isFork,parent",
        ],
        cwd=repo_root,
    )
    if not isinstance(repo_meta, dict):
        raise ValueError(f"Unexpected repo metadata payload for {resolved_repo}")

    canonical_repo = str(repo_meta.get("nameWithOwner") or resolved_repo)
    default_branch_ref = repo_meta.get("defaultBranchRef") or {}
    default_branch = str(default_branch_ref.get("name") or "main")
    is_fork = bool(repo_meta.get("isFork"))
    parent_repo = _extract_parent_repo(repo_meta.get("parent"))

    viewer_payload = _gh_common.gh_json(["api", "user"], cwd=repo_root)
    viewer = (
        str(viewer_payload.get("login", "")).strip()
        if isinstance(viewer_payload, dict)
        else ""
    )

    try:
        secrets = _gh_common.gh_json(
            ["secret", "list", "-R", canonical_repo, "--json", "name"],
            cwd=repo_root,
        )
        has_secret = any(
            isinstance(item, dict) and item.get("name") == "GEMINI_API_KEY"
            for item in (secrets or [])
        )
        gemini_secret_status = "configured" if has_secret else "missing"
    except _gh_common.CommandError:
        gemini_secret_status = "unknown_no_permission"

    open_prs = _gh_common.gh_json(
        [
            "pr",
            "list",
            "-R",
            canonical_repo,
            "--state",
            "open",
            "--limit",
            "50",
            "--json",
            "number,title,url,headRefName,baseRefName,isDraft",
        ],
        cwd=repo_root,
    ) or []

    return build_repo_context(
        repo_root=repo_root,
        current_branch=current_branch,
        head_sha=head_sha,
        dirty_files=dirty_files,
        has_gemini_workflow_local=has_gemini_workflow_local,
        has_gemini_prompt_local=has_gemini_prompt_local,
        instruction_files=instruction_files,
        repo=canonical_repo,
        viewer=viewer,
        default_branch=default_branch,
        is_fork=is_fork,
        parent_repo=parent_repo,
        gemini_secret_status=gemini_secret_status,
        open_prs=open_prs if isinstance(open_prs, list) else [],
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-dir",
        default=".",
        help="Path to the local repository checkout (default: current directory)",
    )
    parser.add_argument(
        "--repo",
        help="Optional GitHub repository slug in owner/repo format",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = inspect_repo_context(repo_dir=args.repo_dir, repo=args.repo)
    except (OSError, ValueError, _gh_common.CommandError) as exc:
        print(f"inspect_repo_context error: {exc}", file=sys.stderr)
        return 2
    _gh_common.emit_json(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
