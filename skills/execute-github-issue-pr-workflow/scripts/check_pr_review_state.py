#!/usr/bin/env python3
"""Read-only Gemini PR Review classifier with anti-false-positive verification."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _gh_common


DEFAULT_WORKFLOW_FILE = "gemini-review.yml"
DEFAULT_BOT_LOGIN = "github-actions[bot]"
MAX_INCREMENTAL_ROUNDS = 2
TRIGGER_LINE_RE = re.compile(r"^(@gemini-cli\s+/review|/gemini\s+review)(\s|$)")
ACTIVE_RUN_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
FAILURE_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}
)

REVIEW_THREADS_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!, $after: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      reviewThreads(first: 100, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          comments(first: 1) {
            nodes {
              url
              bodyText
              author {
                login
              }
            }
          }
        }
      }
    }
  }
}
""".strip()


def _is_trigger_comment(body: str | None) -> bool:
    if not body:
        return False
    lines = body.splitlines()
    if not lines:
        return False
    first_line = lines[0].rstrip("\r")
    return bool(TRIGGER_LINE_RE.match(first_line))


def _sort_key_dt(dt: datetime | None) -> float:
    return dt.timestamp() if dt is not None else float("-inf")


def _extract_unresolved_threads(thread_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unresolved: list[dict[str, Any]] = []
    for node in thread_nodes:
        if not isinstance(node, dict) or node.get("isResolved") is True:
            continue
        comments_obj = node.get("comments") or {}
        comment_nodes = comments_obj.get("nodes") or []
        first_comment = comment_nodes[0] if comment_nodes else {}
        author_obj = first_comment.get("author") or {}
        raw_body = str(first_comment.get("bodyText") or "")
        preview = " ".join(raw_body.split())[:240]
        unresolved.append(
            {
                "id": node.get("id"),
                "path": node.get("path"),
                "line": node.get("line"),
                "is_outdated": bool(node.get("isOutdated")),
                "author": author_obj.get("login"),
                "url": first_comment.get("url"),
                "body_preview": preview,
            }
        )
    return unresolved


def _run_timestamp(run: dict[str, Any]) -> datetime | None:
    return _gh_common.parse_iso_utc(
        run.get("run_started_at") or run.get("created_at"),
        field_name="run_timestamp",
    )


def _run_created_at(run: dict[str, Any]) -> datetime | None:
    return _gh_common.parse_iso_utc(run.get("created_at"), field_name="run.created_at")


def _run_updated_at(run: dict[str, Any]) -> datetime | None:
    return _gh_common.parse_iso_utc(
        run.get("updated_at") or run.get("created_at"),
        field_name="run.updated_at",
    )


def _match_relevant_runs(
    *,
    runs: list[dict[str, Any]],
    pr_number: int,
    head_sha: str,
    head_commit_at: datetime | None,
    trigger_comments: list[tuple[datetime, dict[str, Any]]],
) -> list[dict[str, Any]]:
    head_lower = head_sha.lower()
    matched: list[dict[str, Any]] = []
    non_skipped_issue_comment_exists = False

    candidate_issue_comment_runs: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        event = str(run.get("event") or "")
        created_at = _run_created_at(run)

        if event == "pull_request":
            run_sha = str(run.get("head_sha") or "").lower()
            pr_nums = {
                p.get("number")
                for p in (run.get("pull_requests") or [])
                if isinstance(p, dict)
            }
            if run_sha == head_lower or (
                pr_number in pr_nums
                and head_commit_at is not None
                and created_at is not None
                and created_at >= head_commit_at - timedelta(seconds=60)
            ):
                matched.append(run)
        elif event == "issue_comment":
            if not trigger_comments or created_at is None:
                continue
            if any(
                trig_dt - timedelta(seconds=10)
                <= created_at
                <= trig_dt + timedelta(seconds=120)
                for trig_dt, _ in trigger_comments
            ):
                candidate_issue_comment_runs.append(run)
                if run.get("conclusion") != "skipped":
                    non_skipped_issue_comment_exists = True
        elif event == "workflow_dispatch":
            if (
                head_commit_at is not None
                and created_at is not None
                and created_at >= head_commit_at - timedelta(seconds=5)
            ):
                matched.append(run)

    for run in candidate_issue_comment_runs:
        if non_skipped_issue_comment_exists and run.get("conclusion") == "skipped":
            continue
        matched.append(run)

    matched.sort(key=lambda r: (_sort_key_dt(_run_created_at(r)), int(r.get("id") or 0)))
    return matched


def classify_pr_review_state(
    *,
    repo: str,
    pr: dict[str, Any],
    head_commit_at: datetime | None,
    reviews: list[dict[str, Any]],
    issue_comments: list[dict[str, Any]],
    thread_nodes: list[dict[str, Any]],
    workflow_runs: list[dict[str, Any]],
    workflow_configured: bool,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    bot_login: str = DEFAULT_BOT_LOGIN,
) -> dict[str, Any]:
    """Classify current PR review, thread, and mergeability state (pure function)."""
    owner, name = _gh_common.validate_repo_slug(repo)
    canonical_repo = f"{owner}/{name}"
    pr_number = int(pr["number"])
    pr_state = str(pr.get("state") or "")
    is_draft = bool(pr.get("draft"))
    base_obj = pr.get("base") or {}
    head_obj = pr.get("head") or {}
    base_sha = _gh_common.validate_sha(str(base_obj.get("sha") or ""), "base_sha")
    head_sha = _gh_common.validate_sha(str(head_obj.get("sha") or ""), "head_sha")
    mergeable = pr.get("mergeable")
    mergeable_state = pr.get("mergeable_state")

    trigger_comments: list[tuple[datetime, dict[str, Any]]] = []
    for comment in issue_comments:
        if not isinstance(comment, dict):
            continue
        if not _is_trigger_comment(comment.get("body")):
            continue
        created_at = _gh_common.parse_iso_utc(
            comment.get("created_at"), field_name="comment.created_at"
        )
        if created_at is None:
            continue
        if head_commit_at is None or created_at >= head_commit_at - timedelta(seconds=5):
            trigger_comments.append((created_at, comment))
    trigger_comments.sort(key=lambda item: item[0])

    already_triggered_on_head = len(trigger_comments) > 0
    latest_trigger_comment_url = (
        trigger_comments[-1][1].get("html_url") if trigger_comments else None
    )

    relevant_runs = _match_relevant_runs(
        runs=workflow_runs,
        pr_number=pr_number,
        head_sha=head_sha,
        head_commit_at=head_commit_at,
        trigger_comments=trigger_comments,
    )
    latest_run = relevant_runs[-1] if relevant_runs else None
    latest_run_started_at = _run_timestamp(latest_run) if latest_run else None

    bot_reviews_submitted = [
        r
        for r in reviews
        if isinstance(r, dict)
        and (r.get("user") or {}).get("login") == bot_login
        and str(r.get("state") or "").upper() != "PENDING"
    ]
    distinct_bot_commits = {
        str(r["commit_id"]).lower()
        for r in bot_reviews_submitted
        if r.get("commit_id")
    }
    incremental_rounds_used = max(0, len(distinct_bot_commits) - 1)
    cap_reached = incremental_rounds_used >= MAX_INCREMENTAL_ROUNDS

    landed_candidates: list[tuple[datetime | None, dict[str, Any]]] = []
    for review in bot_reviews_submitted:
        commit_id = str(review.get("commit_id") or "").lower()
        submitted_at = _gh_common.parse_iso_utc(
            review.get("submitted_at"), field_name="review.submitted_at"
        )
        matches_commit = commit_id == head_sha
        matches_timestamp = (
            not commit_id
            and head_commit_at is not None
            and submitted_at is not None
            and submitted_at >= head_commit_at
            and (
                latest_run_started_at is None
                or submitted_at >= latest_run_started_at - timedelta(seconds=30)
            )
        )
        if matches_commit or matches_timestamp:
            landed_candidates.append((submitted_at, review))

    landed_candidates.sort(key=lambda item: (_sort_key_dt(item[0]), int(item[1].get("id") or 0)))
    landed_review_raw = landed_candidates[-1][1] if landed_candidates else None
    landed_review_at = landed_candidates[-1][0] if landed_candidates else None

    decisive_states_by_reviewer: dict[str, str] = {}
    non_bot_reviews = [
        r
        for r in reviews
        if isinstance(r, dict)
        and (r.get("user") or {}).get("login") != bot_login
        and str(r.get("state") or "").upper() in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
    ]
    non_bot_reviews.sort(
        key=lambda r: (
            _sort_key_dt(
                _gh_common.parse_iso_utc(r.get("submitted_at"), field_name="review.submitted_at")
            ),
            int(r.get("id") or 0),
        )
    )
    for review in non_bot_reviews:
        login = str((review.get("user") or {}).get("login") or "")
        if login:
            decisive_states_by_reviewer[login] = str(review.get("state") or "").upper()
    changes_requested_by = sorted(
        login for login, state in decisive_states_by_reviewer.items() if state == "CHANGES_REQUESTED"
    )

    unresolved_threads = _extract_unresolved_threads(thread_nodes)

    active_runs = [
        r
        for r in relevant_runs
        if str(r.get("status") or "").lower() in ACTIVE_RUN_STATUSES
    ]
    newer_active_runs = [
        r
        for r in active_runs
        if landed_review_at is None
        or (
            _run_created_at(r) is not None
            and _run_created_at(r) > landed_review_at
        )
    ]

    failed_runs_after_landed = [
        r
        for r in relevant_runs
        if str(r.get("status") or "").lower() == "completed"
        and str(r.get("conclusion") or "").lower() in FAILURE_CONCLUSIONS
        and landed_review_at is not None
        and _run_updated_at(r) is not None
        and _run_updated_at(r) > landed_review_at
    ]

    active_run_id: int | None = None
    active_run_url: str | None = None

    if is_draft:
        classification = "DRAFT"
        reason = "PR is still in draft state"
    elif pr_state != "open":
        classification = "NOT_OPEN"
        reason = f"PR state is {pr_state!r}, not 'open'"
    elif newer_active_runs:
        active = newer_active_runs[-1]
        active_run_id = int(active["id"]) if active.get("id") is not None else None
        active_run_url = active.get("html_url")
        classification = "IN_PROGRESS"
        reason = f"Gemini PR Review run {active_run_id} is {active.get('status')}"
    elif failed_runs_after_landed:
        failed = failed_runs_after_landed[-1]
        classification = "FAILED"
        reason = (
            f"Latest Gemini PR Review run {failed.get('id')} ended with "
            f"conclusion={failed.get('conclusion')!r} after previous landed review"
        )
    elif landed_review_raw is not None:
        if unresolved_threads:
            classification = "HAS_FINDINGS"
            reason = f"{len(unresolved_threads)} unresolved review thread(s) remain"
        elif mergeable is False or str(mergeable_state or "").lower() == "dirty":
            classification = "CONFLICT"
            reason = f"PR has merge conflict (mergeable={mergeable!r}, mergeable_state={mergeable_state!r})"
        elif changes_requested_by:
            classification = "CHANGES_REQUESTED"
            reason = f"Changes requested by: {', '.join(changes_requested_by)}"
        else:
            classification = "PASSED"
            reason = "Landed non-PENDING Gemini PR Review verified for current HEAD with 0 unresolved threads"
    else:
        latest_status = str(latest_run.get("status") or "").lower() if latest_run else ""
        latest_conclusion = str(latest_run.get("conclusion") or "").lower() if latest_run else ""
        if latest_run is not None and latest_status == "completed":
            if latest_conclusion == "success":
                classification = "SILENT_NOOP"
                reason = (
                    f"Run {latest_run.get('id')} exited success without a landed "
                    f"non-PENDING review by {bot_login} for HEAD {head_sha[:12]}"
                )
            elif latest_conclusion in FAILURE_CONCLUSIONS:
                classification = "FAILED"
                reason = f"Run {latest_run.get('id')} ended with conclusion={latest_conclusion!r}"
            elif latest_conclusion == "skipped":
                classification = "SKIPPED"
                reason = f"Run {latest_run.get('id')} was skipped"
            else:
                classification = "NOT_TRIGGERED"
                reason = f"Run {latest_run.get('id')} had conclusion={latest_conclusion!r}"
        else:
            classification = "NOT_TRIGGERED"
            reason = (
                "Gemini PR Review workflow is not configured"
                if not workflow_configured
                else f"No Gemini PR Review run or landed review found for HEAD {head_sha[:12]}"
            )

    landed_review_summary = None
    if landed_review_raw is not None:
        landed_review_summary = {
            "id": landed_review_raw.get("id"),
            "state": landed_review_raw.get("state"),
            "commit_id": landed_review_raw.get("commit_id"),
            "submitted_at": landed_review_raw.get("submitted_at"),
            "html_url": landed_review_raw.get("html_url"),
            "author": (landed_review_raw.get("user") or {}).get("login"),
        }

    latest_run_summary = None
    if latest_run is not None:
        latest_run_summary = {
            "id": latest_run.get("id"),
            "event": latest_run.get("event"),
            "status": latest_run.get("status"),
            "conclusion": latest_run.get("conclusion"),
            "html_url": latest_run.get("html_url"),
            "created_at": latest_run.get("created_at"),
            "updated_at": latest_run.get("updated_at"),
        }

    return {
        "repo": canonical_repo,
        "pr_number": pr_number,
        "pr_url": str(pr.get("html_url") or _gh_common.pr_url(canonical_repo, pr_number)),
        "state": pr_state,
        "draft": is_draft,
        "merged": bool(pr.get("merged")),
        "merge_commit_sha": pr.get("merge_commit_sha"),
        "base_ref": base_obj.get("ref"),
        "base_sha": base_sha,
        "head_ref": head_obj.get("ref"),
        "head_sha": head_sha,
        "head_commit_at_utc": head_commit_at.isoformat() if head_commit_at else None,
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "workflow_file": workflow_file,
        "workflow_configured": bool(workflow_configured),
        "classification": classification,
        "reason": reason,
        "active_run_id": active_run_id,
        "active_run_url": active_run_url,
        "latest_run": latest_run_summary,
        "landed_review": landed_review_summary,
        "already_triggered_on_head": already_triggered_on_head,
        "latest_trigger_comment_url": latest_trigger_comment_url,
        "unresolved_threads_count": len(unresolved_threads),
        "unresolved_threads": unresolved_threads,
        "changes_requested_by": changes_requested_by,
        "incremental_rounds_used": incremental_rounds_used,
        "max_incremental_rounds": MAX_INCREMENTAL_ROUNDS,
        "cap_reached": cap_reached,
    }


def _fetch_unresolved_thread_nodes(
    *,
    owner: str,
    name: str,
    pr_number: int,
) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        args = [
            "api",
            "graphql",
            "-F",
            f"owner={owner}",
            "-F",
            f"repo={name}",
            "-F",
            f"pr={pr_number}",
        ]
        if after is not None:
            args.extend(["-F", f"after={after}"])
        args.extend(["-f", f"query={REVIEW_THREADS_QUERY}"])
        resp = _gh_common.gh_json(args)
        threads = (
            ((resp or {}).get("data") or {}).get("repository") or {}
        ).get("pullRequest") or {}
        rt = threads.get("reviewThreads") or {}
        page_nodes = rt.get("nodes") or []
        nodes.extend(n for n in page_nodes if isinstance(n, dict))
        page_info = rt.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        after = str(page_info["endCursor"])
    return nodes


def inspect_pr_review_state(
    *,
    pr_number: int,
    repo: str | None = None,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    bot_login: str = DEFAULT_BOT_LOGIN,
) -> dict[str, Any]:
    """Fetch PR, commit, reviews, comments, GraphQL threads, and runs from GitHub."""
    if type(pr_number) is not int or pr_number <= 0:
        raise ValueError(f"pr_number must be a positive integer, got {pr_number!r}")

    resolved_repo = repo or _gh_common.resolve_repo_from_cwd()
    owner, name = _gh_common.validate_repo_slug(resolved_repo)
    canonical_repo = f"{owner}/{name}"

    pr = _gh_common.gh_json(["api", f"repos/{canonical_repo}/pulls/{pr_number}"])
    if not isinstance(pr, dict):
        raise ValueError(f"Unexpected PR payload for #{pr_number}")

    head_sha = _gh_common.validate_sha(str((pr.get("head") or {}).get("sha") or ""), "head_sha")
    commit_payload = _gh_common.gh_json(
        ["api", f"repos/{canonical_repo}/commits/{head_sha}"]
    )
    commit_meta = (commit_payload or {}).get("commit") or {}
    raw_commit_date = (
        (commit_meta.get("committer") or {}).get("date")
        or (commit_meta.get("author") or {}).get("date")
    )
    head_commit_at = _gh_common.parse_iso_utc(raw_commit_date, field_name="head_commit_at")

    reviews = _gh_common.gh_api_paginated(f"repos/{canonical_repo}/pulls/{pr_number}/reviews")
    issue_comments = _gh_common.gh_api_paginated(
        f"repos/{canonical_repo}/issues/{pr_number}/comments"
    )
    thread_nodes = _fetch_unresolved_thread_nodes(
        owner=owner, name=name, pr_number=pr_number
    )

    workflow_configured = True
    workflow_runs: list[dict[str, Any]] = []
    try:
        runs_payload = _gh_common.gh_json(
            [
                "api",
                f"repos/{canonical_repo}/actions/workflows/{workflow_file}/runs?per_page=30",
            ]
        )
        if isinstance(runs_payload, dict):
            workflow_runs = [
                r for r in (runs_payload.get("workflow_runs") or []) if isinstance(r, dict)
            ]
    except _gh_common.CommandError as exc:
        err_lower = exc.stderr.lower()
        if "404" in err_lower or "not found" in err_lower:
            workflow_configured = False
        else:
            raise

    return classify_pr_review_state(
        repo=canonical_repo,
        pr=pr,
        head_commit_at=head_commit_at,
        reviews=reviews,
        issue_comments=issue_comments,
        thread_nodes=thread_nodes,
        workflow_runs=workflow_runs,
        workflow_configured=workflow_configured,
        workflow_file=workflow_file,
        bot_login=bot_login,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, type=int, help="Pull Request number")
    parser.add_argument("--repo", help="GitHub repository in owner/repo format")
    parser.add_argument(
        "--workflow-file",
        default=DEFAULT_WORKFLOW_FILE,
        help=f"Workflow filename (default: {DEFAULT_WORKFLOW_FILE})",
    )
    parser.add_argument(
        "--bot-login",
        default=DEFAULT_BOT_LOGIN,
        help=f"Expected reviewer login (default: {DEFAULT_BOT_LOGIN})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = inspect_pr_review_state(
            pr_number=args.pr,
            repo=args.repo,
            workflow_file=args.workflow_file,
            bot_login=args.bot_login,
        )
    except (ValueError, _gh_common.CommandError) as exc:
        print(f"check_pr_review_state error: {exc}", file=sys.stderr)
        return 2
    _gh_common.emit_json(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
