#!/usr/bin/env python3
"""Idempotent Gemini PR Review trigger on the current PR HEAD."""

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


def build_trigger_comment_body(
    *,
    focus: str | None = None,
    executor: str | None = None,
) -> str:
    """Format a comment body with ``/gemini review`` strictly on line 1."""
    clean_focus = " ".join(str(focus or "").split())
    first_line = f"/gemini review {clean_focus}" if clean_focus else "/gemini review"
    clean_executor = " ".join(str(executor or "").split())
    if clean_executor:
        return f"{first_line}\n\n执行者: {clean_executor}"
    return first_line


def evaluate_trigger_guard(
    state: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any] | None:
    """Return a skip decision dict if triggering should be avoided, else None."""
    if force:
        return None
    classification = str(state.get("classification") or "")
    if classification == "IN_PROGRESS":
        return {
            "repo": state.get("repo"),
            "pr_number": state.get("pr_number"),
            "head_sha": state.get("head_sha"),
            "triggered": False,
            "action": "already_in_progress",
            "reason": state.get("reason"),
            "url": state.get("active_run_url"),
        }
    if classification == "PASSED":
        landed = state.get("landed_review") or {}
        return {
            "repo": state.get("repo"),
            "pr_number": state.get("pr_number"),
            "head_sha": state.get("head_sha"),
            "triggered": False,
            "action": "already_reviewed",
            "reason": state.get("reason"),
            "url": landed.get("html_url") or state.get("pr_url"),
        }
    if state.get("already_triggered_on_head"):
        return {
            "repo": state.get("repo"),
            "pr_number": state.get("pr_number"),
            "head_sha": state.get("head_sha"),
            "triggered": False,
            "action": "already_triggered",
            "reason": "A /gemini review trigger comment already exists for the current HEAD",
            "url": state.get("latest_trigger_comment_url") or state.get("pr_url"),
        }
    if classification == "NOT_OPEN":
        return {
            "repo": state.get("repo"),
            "pr_number": state.get("pr_number"),
            "head_sha": state.get("head_sha"),
            "triggered": False,
            "action": "pr_not_open",
            "reason": state.get("reason"),
            "url": state.get("pr_url"),
        }
    return None


def trigger_gemini_review(
    *,
    pr_number: int,
    repo: str | None = None,
    focus: str | None = None,
    executor: str | None = None,
    method: str = "comment",
    workflow_file: str = check_pr_review_state.DEFAULT_WORKFLOW_FILE,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Trigger Gemini PR Review idempotently via comment or workflow_dispatch."""
    if method not in ("comment", "dispatch"):
        raise ValueError(f"Unsupported trigger method: {method!r}")

    state = check_pr_review_state.inspect_pr_review_state(
        pr_number=pr_number,
        repo=repo,
        workflow_file=workflow_file,
    )
    guard = evaluate_trigger_guard(state, force=force)
    if guard is not None:
        return guard

    canonical_repo = str(state["repo"])
    head_sha = str(state["head_sha"])

    if method == "comment":
        body = build_trigger_comment_body(focus=focus, executor=executor)
        if dry_run:
            return {
                "repo": canonical_repo,
                "pr_number": pr_number,
                "head_sha": head_sha,
                "triggered": False,
                "dry_run": True,
                "action": "would_comment",
                "method": "comment",
                "comment_body": body,
                "url": state.get("pr_url"),
            }
        resp = _gh_common.gh_json(
            [
                "api",
                "-X",
                "POST",
                f"repos/{canonical_repo}/issues/{pr_number}/comments",
                "-f",
                f"body={body}",
            ]
        )
        return {
            "repo": canonical_repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "triggered": True,
            "action": "triggered",
            "method": "comment",
            "comment_body": body,
            "url": (resp or {}).get("html_url") if isinstance(resp, dict) else state.get("pr_url"),
        }

    # method == "dispatch"
    cmd_args = [
        "gh",
        "workflow",
        "run",
        workflow_file,
        "-R",
        canonical_repo,
        "-f",
        f"pr_number={pr_number}",
    ]
    clean_focus = " ".join(str(focus or "").split())
    if clean_focus:
        cmd_args.extend(["-f", f"additional_context={clean_focus}"])
    if dry_run:
        return {
            "repo": canonical_repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "triggered": False,
            "dry_run": True,
            "action": "would_dispatch",
            "method": "dispatch",
            "command": cmd_args,
            "url": f"https://github.com/{canonical_repo}/actions/workflows/{workflow_file}",
        }
    _gh_common.run_cmd(cmd_args, check=True)
    return {
        "repo": canonical_repo,
        "pr_number": pr_number,
        "head_sha": head_sha,
        "triggered": True,
        "action": "triggered",
        "method": "dispatch",
        "url": f"https://github.com/{canonical_repo}/actions/workflows/{workflow_file}",
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, type=int, help="Pull Request number")
    parser.add_argument("--repo", help="GitHub repository in owner/repo format")
    parser.add_argument("--focus", help="Optional focus text appended on line 1 after /gemini review")
    parser.add_argument("--executor", help="Optional executor label placed after line 1")
    parser.add_argument(
        "--method",
        choices=("comment", "dispatch"),
        default="comment",
        help="Trigger mechanism (default: comment)",
    )
    parser.add_argument(
        "--workflow-file",
        default=check_pr_review_state.DEFAULT_WORKFLOW_FILE,
        help=f"Workflow filename (default: {check_pr_review_state.DEFAULT_WORKFLOW_FILE})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Trigger even if already reviewed, in progress, or triggered on current HEAD",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect state and show planned trigger without posting",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = trigger_gemini_review(
            pr_number=args.pr,
            repo=args.repo,
            focus=args.focus,
            executor=args.executor,
            method=args.method,
            workflow_file=args.workflow_file,
            force=args.force,
            dry_run=args.dry_run,
        )
    except (ValueError, _gh_common.CommandError) as exc:
        print(f"trigger_gemini_review error: {exc}", file=sys.stderr)
        return 2
    _gh_common.emit_json(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
