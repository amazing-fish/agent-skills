#!/usr/bin/env python3
"""Fail-closed pre-merge gate evaluator, atomic PR merger, and ff-only local sync."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _gh_common
import check_pr_review_state


BLOCKED_MERGEABLE_STATES = frozenset({"dirty", "blocked", "unknown"})
MERGE_METHODS = frozenset({"merge", "squash", "rebase"})


def evaluate_merge_gates(
    *,
    review_state: dict[str, Any],
    expected_base: str,
    expected_head: str,
    is_user_owned: bool,
    allow_external: bool = False,
    approved_by_human: bool = False,
) -> dict[str, Any]:
    """Evaluate all hard merge gates fail-closed (pure function)."""
    failed_gates: list[str] = []

    normalized_base: str | None = None
    normalized_head: str | None = None
    try:
        normalized_base = _gh_common.validate_sha(expected_base, "expected_base")
    except ValueError as exc:
        failed_gates.append(f"invalid_expected_base_sha: {exc}")

    try:
        normalized_head = _gh_common.validate_sha(expected_head, "expected_head")
    except ValueError as exc:
        failed_gates.append(f"invalid_expected_head_sha: {exc}")

    if not is_user_owned and not (allow_external and approved_by_human):
        failed_gates.append(
            "external_upstream_requires_explicit_approval: "
            "pass both --allow-external and --approved-by-human after human authorization"
        )

    pr_state = str(review_state.get("state") or "")
    is_draft = bool(review_state.get("draft"))
    if pr_state != "open":
        failed_gates.append(f"pr_not_open: state={pr_state!r}")
    if is_draft:
        failed_gates.append("pr_is_draft")

    live_base = str(review_state.get("base_sha") or "").lower()
    live_head = str(review_state.get("head_sha") or "").lower()
    if normalized_base is not None and live_base != normalized_base:
        failed_gates.append(
            f"base_sha_mismatch: expected={normalized_base} live={live_base}"
        )
    if normalized_head is not None and live_head != normalized_head:
        failed_gates.append(
            f"head_sha_mismatch: expected={normalized_head} live={live_head}"
        )

    classification = str(review_state.get("classification") or "")
    if classification != "PASSED":
        failed_gates.append(
            f"review_not_passed: classification={classification!r} ({review_state.get('reason')})"
        )

    unresolved_count = int(review_state.get("unresolved_threads_count") or 0)
    unresolved_list = review_state.get("unresolved_threads") or []
    if unresolved_count > 0 or len(unresolved_list) > 0:
        failed_gates.append(
            f"unresolved_threads_remain: count={max(unresolved_count, len(unresolved_list))}"
        )

    mergeable = review_state.get("mergeable")
    mergeable_state = str(review_state.get("mergeable_state") or "").lower()
    if mergeable is None:
        failed_gates.append("mergeability_unknown_retry: GitHub mergeable status is still null")
    elif mergeable is not True:
        failed_gates.append(
            f"pr_not_mergeable: mergeable={mergeable!r} mergeable_state={mergeable_state!r}"
        )
    elif mergeable_state in BLOCKED_MERGEABLE_STATES:
        failed_gates.append(f"mergeable_state_blocked: mergeable_state={mergeable_state!r}")

    return {
        "passed": len(failed_gates) == 0,
        "failed_gates": failed_gates,
        "repo": review_state.get("repo"),
        "pr_number": review_state.get("pr_number"),
        "pr_url": review_state.get("pr_url"),
        "expected_base_sha": normalized_base or expected_base,
        "expected_head_sha": normalized_head or expected_head,
        "live_base_sha": live_base,
        "live_head_sha": live_head,
        "is_user_owned": bool(is_user_owned),
        "classification": classification,
        "unresolved_threads_count": max(unresolved_count, len(unresolved_list)),
        "mergeable": mergeable,
        "mergeable_state": mergeable_state or None,
    }


def _ensure_clean_local_repo_root(repo_dir: str | Path) -> Path:
    target_dir = Path(repo_dir).resolve()
    top_proc = _gh_common.run_cmd(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=target_dir,
        check=True,
    )
    repo_root = Path(top_proc.stdout.strip()).resolve()

    status_proc = _gh_common.run_cmd(
        ["git", "status", "--porcelain"],
        cwd=repo_root,
        check=True,
    )
    dirty_files = [line for line in status_proc.stdout.splitlines() if line.strip()]
    if dirty_files:
        raise ValueError(
            "Local working tree is dirty; refusing to sync default branch over uncommitted changes"
        )
    return repo_root


def _sync_local_default_branch(
    *,
    repo_dir: str | Path,
    default_branch: str,
) -> dict[str, Any]:
    repo_root = _ensure_clean_local_repo_root(repo_dir)
    _gh_common.run_cmd(["git", "fetch", "origin", default_branch], cwd=repo_root, check=True)
    _gh_common.run_cmd(["git", "checkout", default_branch], cwd=repo_root, check=True)
    _gh_common.run_cmd(
        ["git", "merge", "--ff-only", f"origin/{default_branch}"],
        cwd=repo_root,
        check=True,
    )
    head_proc = _gh_common.run_cmd(["git", "rev-parse", "HEAD"], cwd=repo_root, check=True)
    local_head = _gh_common.validate_sha(head_proc.stdout.strip(), "local_head_sha")
    return {
        "repo_root": str(repo_root),
        "default_branch": default_branch,
        "local_head_sha": local_head,
    }


def gate_and_merge_pr(
    *,
    pr_number: int,
    expected_base: str,
    expected_head: str,
    repo: str | None = None,
    method: str = "merge",
    delete_branch: bool = False,
    check_only: bool = False,
    sync_local: bool = False,
    repo_dir: str | Path = ".",
    allow_external: bool = False,
    approved_by_human: bool = False,
    workflow_file: str = check_pr_review_state.DEFAULT_WORKFLOW_FILE,
) -> dict[str, Any]:
    """Verify merge gates, optionally merge atomically, and optionally ff-sync local default."""
    if method not in MERGE_METHODS:
        raise ValueError(f"Unsupported merge method: {method!r}")

    resolved_repo = repo or _gh_common.resolve_repo_from_cwd(repo_dir)
    owner, name = _gh_common.validate_repo_slug(resolved_repo)
    canonical_repo = f"{owner}/{name}"

    viewer_payload = _gh_common.gh_json(["api", "user"])
    viewer = (
        str(viewer_payload.get("login", "")).strip()
        if isinstance(viewer_payload, dict)
        else ""
    )
    is_user_owned = bool(viewer) and owner.lower() == viewer.lower()

    review_state = check_pr_review_state.inspect_pr_review_state(
        pr_number=pr_number,
        repo=canonical_repo,
        workflow_file=workflow_file,
    )
    gate_result = evaluate_merge_gates(
        review_state=review_state,
        expected_base=expected_base,
        expected_head=expected_head,
        is_user_owned=is_user_owned,
        allow_external=allow_external,
        approved_by_human=approved_by_human,
    )

    if check_only or not gate_result["passed"]:
        gate_result["merged"] = False
        gate_result["check_only"] = bool(check_only)
        return gate_result

    if sync_local:
        _ensure_clean_local_repo_root(repo_dir)

    merge_cmd = [
        "gh",
        "pr",
        "merge",
        str(pr_number),
        "-R",
        canonical_repo,
        f"--{method}",
        "--match-head-commit",
        gate_result["expected_head_sha"],
    ]
    if delete_branch:
        merge_cmd.append("--delete-branch")

    merge_cwd = Path(repo_dir).resolve() if sync_local else None
    _gh_common.run_cmd(merge_cmd, cwd=merge_cwd, check=True)

    post_pr = _gh_common.gh_json(["api", f"repos/{canonical_repo}/pulls/{pr_number}"])
    if not isinstance(post_pr, dict) or not post_pr.get("merged"):
        raise ValueError(f"Merge command exited 0 but PR #{pr_number} is not marked merged")

    merge_commit_sha = _gh_common.validate_sha(
        str(post_pr.get("merge_commit_sha") or ""),
        "merge_commit_sha",
    )
    result: dict[str, Any] = {
        **gate_result,
        "merged": True,
        "check_only": False,
        "merge_method": method,
        "merge_commit_sha": merge_commit_sha,
        "merge_commit_url": _gh_common.commit_url(canonical_repo, merge_commit_sha),
    }

    if sync_local:
        repo_meta = _gh_common.gh_json(
            ["repo", "view", canonical_repo, "--json", "defaultBranchRef"],
            cwd=repo_dir,
        )
        default_branch = str(
            ((repo_meta or {}).get("defaultBranchRef") or {}).get("name") or "main"
        )
        result["local_sync"] = _sync_local_default_branch(
            repo_dir=repo_dir,
            default_branch=default_branch,
        )

    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, type=int, help="Pull Request number")
    parser.add_argument(
        "--expected-base",
        required=True,
        help="Verified 40-character PR base commit SHA",
    )
    parser.add_argument(
        "--expected-head",
        required=True,
        help="Verified 40-character PR HEAD commit SHA",
    )
    parser.add_argument("--repo", help="GitHub repository in owner/repo format")
    parser.add_argument(
        "--method",
        choices=sorted(MERGE_METHODS),
        default="merge",
        help="GitHub merge strategy (default: merge)",
    )
    parser.add_argument(
        "--delete-branch",
        action="store_true",
        help="Delete branch after merging",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Evaluate merge gates without merging",
    )
    parser.add_argument(
        "--sync-local",
        action="store_true",
        help="Fast-forward local default branch after merging",
    )
    parser.add_argument(
        "--repo-dir",
        default=".",
        help="Local repository path used with --sync-local (default: current directory)",
    )
    parser.add_argument(
        "--allow-external",
        action="store_true",
        help="Permit merging an external upstream PR when paired with --approved-by-human",
    )
    parser.add_argument(
        "--approved-by-human",
        action="store_true",
        help="Confirm explicit human approval naming PR, base SHA, and HEAD SHA",
    )
    parser.add_argument(
        "--workflow-file",
        default=check_pr_review_state.DEFAULT_WORKFLOW_FILE,
        help=f"Workflow filename (default: {check_pr_review_state.DEFAULT_WORKFLOW_FILE})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = gate_and_merge_pr(
            pr_number=args.pr,
            expected_base=args.expected_base,
            expected_head=args.expected_head,
            repo=args.repo,
            method=args.method,
            delete_branch=args.delete_branch,
            check_only=args.check_only,
            sync_local=args.sync_local,
            repo_dir=args.repo_dir,
            allow_external=args.allow_external,
            approved_by_human=args.approved_by_human,
            workflow_file=args.workflow_file,
        )
    except (OSError, ValueError, _gh_common.CommandError) as exc:
        print(f"gate_and_merge_pr error: {exc}", file=sys.stderr)
        return 2

    _gh_common.emit_json(payload)
    return 0 if payload.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
