import importlib
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skills" / "execute-github-issue-pr-workflow" / "scripts"
ASSETS_DIR = ROOT / "skills" / "execute-github-issue-pr-workflow" / "assets"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

_gh_common = importlib.import_module("_gh_common")
inspect_repo_context = importlib.import_module("inspect_repo_context")
check_pr_review_state = importlib.import_module("check_pr_review_state")
trigger_gemini_review = importlib.import_module("trigger_gemini_review")
gate_and_merge_pr = importlib.import_module("gate_and_merge_pr")
bootstrap_gemini_review = importlib.import_module("bootstrap_gemini_review")


BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
OLD_SHA = "c" * 40
MAIN_SHA = "d" * 40
MERGE_SHA = "e" * 40


def _pr_payload(
    *,
    number: int = 12,
    state: str = "open",
    draft: bool = False,
    base_sha: str = BASE_SHA,
    head_sha: str = HEAD_SHA,
    mergeable: bool | None = True,
    mergeable_state: str = "clean",
    merged: bool = False,
    merge_commit_sha: str | None = None,
) -> dict:
    return {
        "number": number,
        "state": state,
        "draft": draft,
        "html_url": f"https://github.com/amazing-fish/demo/pull/{number}",
        "base": {"ref": "main", "sha": base_sha},
        "head": {"ref": "feat/issue-1", "sha": head_sha},
        "mergeable": mergeable,
        "mergeable_state": mergeable_state,
        "merged": merged,
        "merge_commit_sha": merge_commit_sha,
    }


class GhCommonTests(unittest.TestCase):
    def test_validate_repo_slug_and_urls(self):
        self.assertEqual(("amazing-fish", "agent-skills"), _gh_common.validate_repo_slug("amazing-fish/agent-skills"))
        self.assertEqual(
            f"https://github.com/amazing-fish/demo/commit/{HEAD_SHA}",
            _gh_common.commit_url("amazing-fish/demo", HEAD_SHA.upper()),
        )
        self.assertEqual(
            "https://github.com/amazing-fish/demo/pull/42",
            _gh_common.pr_url("amazing-fish/demo", 42),
        )
        for bad in ("noslash", "a/b/c", "../repo", "owner/..", "owner/repo with space"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    _gh_common.validate_repo_slug(bad)

    def test_validate_sha_rejects_short_or_non_hex(self):
        self.assertEqual(HEAD_SHA, _gh_common.validate_sha(HEAD_SHA.upper()))
        for bad in ("abc1234", "z" * 40, "a" * 39, "a" * 41):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    _gh_common.validate_sha(bad)

    def test_parse_iso_utc_normalizes_offsets_and_rejects_naive(self):
        dt = _gh_common.parse_iso_utc("2026-12-07T08:00:00+08:00")
        self.assertEqual(datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc), dt)
        self.assertEqual(
            datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc),
            _gh_common.parse_iso_utc("2026-12-07T00:00:00Z"),
        )
        self.assertIsNone(_gh_common.parse_iso_utc(None))
        with self.assertRaises(ValueError):
            _gh_common.parse_iso_utc("2026-12-07T00:00:00")

    def test_flatten_slurped_pages_handles_multi_page_arrays(self):
        self.assertEqual([1, 2, 3], _gh_common.flatten_slurped_pages([[1, 2], [3]]))
        self.assertEqual([], _gh_common.flatten_slurped_pages([[]]))
        self.assertEqual([], _gh_common.flatten_slurped_pages(None))

        with patch.object(
            _gh_common,
            "gh_json",
            return_value=[[{"id": 1}], [{"id": 2}]],
        ) as mock_gh:
            items = _gh_common.gh_api_paginated("repos/a/b/pulls/1/reviews")
        mock_gh.assert_called_once_with(
            ["api", "--paginate", "--slurp", "repos/a/b/pulls/1/reviews"],
            cwd=None,
            timeout=60,
        )
        self.assertEqual([{"id": 1}, {"id": 2}], items)


class InspectRepoContextTests(unittest.TestCase):
    def test_build_repo_context_classifies_ownership_and_bootstrap(self):
        owned = inspect_repo_context.build_repo_context(
            repo_root="/tmp/demo",
            current_branch="feat/x",
            head_sha=HEAD_SHA,
            dirty_files=[],
            has_gemini_workflow_local=False,
            has_gemini_prompt_local=False,
            instruction_files=["AGENTS.md", "README.md"],
            repo="Amazing-Fish/demo",
            viewer="amazing-fish",
            default_branch="main",
            is_fork=False,
            parent_repo=None,
            gemini_secret_status="missing",
            open_prs=[],
        )
        self.assertTrue(owned["is_user_owned"])
        self.assertEqual("user_owned", owned["ownership_mode"])
        self.assertTrue(owned["bootstrap_required"])
        self.assertTrue(owned["working_tree_clean"])

        external = inspect_repo_context.build_repo_context(
            repo_root="/tmp/fork",
            current_branch="main",
            head_sha=HEAD_SHA,
            dirty_files=[" M README.md"],
            has_gemini_workflow_local=True,
            has_gemini_prompt_local=True,
            instruction_files=["README.md"],
            repo="upstream-org/project",
            viewer="amazing-fish",
            default_branch="main",
            is_fork=True,
            parent_repo="upstream-org/project",
            gemini_secret_status="unknown_no_permission",
            open_prs=[{"number": 7}],
        )
        self.assertFalse(external["is_user_owned"])
        self.assertEqual("external_upstream", external["ownership_mode"])
        self.assertFalse(external["bootstrap_required"])
        self.assertFalse(external["working_tree_clean"])

        external_no_workflow = inspect_repo_context.build_repo_context(
            repo_root="/tmp/fork",
            current_branch="main",
            head_sha=HEAD_SHA,
            dirty_files=[],
            has_gemini_workflow_local=False,
            has_gemini_prompt_local=False,
            instruction_files=["README.md"],
            repo="upstream-org/project",
            viewer="amazing-fish",
            default_branch="main",
            is_fork=True,
            parent_repo="upstream-org/project",
            gemini_secret_status="unknown_no_permission",
            open_prs=[],
        )
        self.assertFalse(external_no_workflow["bootstrap_required"])

    def test_inspect_repo_context_handles_403_secret_error_gracefully(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "README.md").write_text("hi\n", encoding="utf-8")
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "gemini-review.yml").write_text("name: Gemini\n", encoding="utf-8")

            def fake_run_cmd(args, *, cwd=None, check=True, timeout=60):
                cmd_str = " ".join(args)
                if "rev-parse --show-toplevel" in cmd_str:
                    return subprocess.CompletedProcess(args, 0, f"{root}\n", "")
                if "branch --show-current" in cmd_str:
                    return subprocess.CompletedProcess(args, 0, "main\n", "")
                if "rev-parse HEAD" in cmd_str:
                    return subprocess.CompletedProcess(args, 0, f"{HEAD_SHA}\n", "")
                if "status --porcelain" in cmd_str:
                    return subprocess.CompletedProcess(args, 0, "", "")
                raise AssertionError(f"Unexpected cmd: {args}")

            def fake_gh_json(args, *, cwd=None, timeout=60):
                if args[:2] == ["repo", "view"] and "nameWithOwner,owner" in " ".join(args):
                    return {
                        "nameWithOwner": "amazing-fish/demo",
                        "defaultBranchRef": {"name": "main"},
                        "isFork": False,
                        "parent": None,
                    }
                if args == ["repo", "view", "--json", "nameWithOwner"]:
                    return {"nameWithOwner": "amazing-fish/demo"}
                if args == ["api", "user"]:
                    return {"login": "amazing-fish"}
                if args[:2] == ["secret", "list"]:
                    raise _gh_common.CommandError(1, "HTTP 403 Forbidden", args)
                if args[:2] == ["pr", "list"]:
                    return []
                raise AssertionError(f"Unexpected gh_json: {args}")

            with (
                patch.object(_gh_common, "run_cmd", side_effect=fake_run_cmd),
                patch.object(_gh_common, "gh_json", side_effect=fake_gh_json),
            ):
                ctx = inspect_repo_context.inspect_repo_context(repo_dir=root)

        self.assertEqual("unknown_no_permission", ctx["gemini_secret_status"])
        self.assertTrue(ctx["has_gemini_workflow_local"])
        self.assertFalse(ctx["has_gemini_prompt_local"])
        self.assertFalse(ctx["bootstrap_required"])
        self.assertEqual(["README.md"], ctx["instruction_files"])


class CheckPrReviewStateTests(unittest.TestCase):
    def setUp(self):
        self.head_commit_at = datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc)

    def _classify(
        self,
        *,
        pr=None,
        reviews=None,
        issue_comments=None,
        thread_nodes=None,
        workflow_runs=None,
        workflow_configured=True,
    ):
        return check_pr_review_state.classify_pr_review_state(
            repo="amazing-fish/demo",
            pr=pr or _pr_payload(),
            head_commit_at=self.head_commit_at,
            reviews=reviews or [],
            issue_comments=issue_comments or [],
            thread_nodes=thread_nodes or [],
            workflow_runs=workflow_runs or [],
            workflow_configured=workflow_configured,
        )

    def test_passed_when_landed_review_matches_head_and_no_unresolved_threads(self):
        res = self._classify(
            reviews=[
                {
                    "id": 1,
                    "user": {"login": "github-actions[bot]"},
                    "state": "COMMENTED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": "2026-12-07T08:02:00Z",
                    "html_url": "https://github.com/amazing-fish/demo/pull/12#pullrequestreview-1",
                }
            ],
            thread_nodes=[{"id": "t1", "isResolved": True, "comments": {"nodes": []}}],
            workflow_runs=[
                {
                    "id": 100,
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "success",
                    "head_sha": HEAD_SHA,
                    "created_at": "2026-12-07T08:00:10Z",
                    "updated_at": "2026-12-07T08:02:05Z",
                }
            ],
        )
        self.assertEqual("PASSED", res["classification"])
        self.assertEqual(0, res["unresolved_threads_count"])
        self.assertEqual(0, res["incremental_rounds_used"])
        self.assertFalse(res["cap_reached"])

    def test_silent_noop_on_green_run_with_no_pending_only_or_stale_review(self):
        green_run = [
            {
                "id": 101,
                "event": "pull_request",
                "status": "completed",
                "conclusion": "success",
                "head_sha": HEAD_SHA,
                "created_at": "2026-12-07T08:00:10Z",
                "updated_at": "2026-12-07T08:01:00Z",
            }
        ]
        # 0 landed reviews
        self.assertEqual("SILENT_NOOP", self._classify(workflow_runs=green_run)["classification"])
        # PENDING-only review
        pending_only = [
            {
                "id": 2,
                "user": {"login": "github-actions[bot]"},
                "state": "PENDING",
                "commit_id": HEAD_SHA,
                "submitted_at": None,
            }
        ]
        self.assertEqual(
            "SILENT_NOOP",
            self._classify(reviews=pending_only, workflow_runs=green_run)["classification"],
        )
        # Stale commit review
        stale_review = [
            {
                "id": 3,
                "user": {"login": "github-actions[bot]"},
                "state": "COMMENTED",
                "commit_id": OLD_SHA,
                "submitted_at": "2026-12-07T07:50:00Z",
            }
        ]
        self.assertEqual(
            "SILENT_NOOP",
            self._classify(reviews=stale_review, workflow_runs=green_run)["classification"],
        )

    def test_issue_comment_run_matches_even_when_run_head_sha_is_main_and_skips_unrelated_skipped(self):
        comments = [
            {
                "id": 50,
                "body": "/gemini review\n\n执行者: Antigravity (devbox)",
                "created_at": "2026-12-07T08:01:00Z",
                "html_url": "https://github.com/amazing-fish/demo/pull/12#issuecomment-50",
            }
        ]
        runs = [
            {
                "id": 200,
                "event": "issue_comment",
                "status": "in_progress",
                "conclusion": None,
                "head_sha": MAIN_SHA,
                "pull_requests": [],
                "created_at": "2026-12-07T08:01:02Z",
                "html_url": "https://github.com/amazing-fish/demo/actions/runs/200",
            },
            {
                "id": 201,
                "event": "issue_comment",
                "status": "completed",
                "conclusion": "skipped",
                "head_sha": MAIN_SHA,
                "pull_requests": [],
                "created_at": "2026-12-07T08:01:10Z",
                "updated_at": "2026-12-07T08:01:11Z",
            },
        ]
        res = self._classify(issue_comments=comments, workflow_runs=runs)
        self.assertEqual("IN_PROGRESS", res["classification"])
        self.assertEqual(200, res["active_run_id"])
        self.assertTrue(res["already_triggered_on_head"])

    def test_active_retrigger_run_overrides_earlier_landed_review_on_same_head(self):
        res = self._classify(
            reviews=[
                {
                    "id": 10,
                    "user": {"login": "github-actions[bot]"},
                    "state": "COMMENTED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": "2026-12-07T08:02:00Z",
                }
            ],
            issue_comments=[
                {
                    "id": 51,
                    "body": "@gemini-cli /review focus on security",
                    "created_at": "2026-12-07T08:05:00Z",
                    "html_url": "https://github.com/amazing-fish/demo/pull/12#issuecomment-51",
                }
            ],
            workflow_runs=[
                {
                    "id": 202,
                    "event": "issue_comment",
                    "status": "queued",
                    "conclusion": None,
                    "head_sha": MAIN_SHA,
                    "created_at": "2026-12-07T08:05:02Z",
                    "html_url": "https://github.com/amazing-fish/demo/actions/runs/202",
                }
            ],
        )
        self.assertEqual("IN_PROGRESS", res["classification"])
        self.assertEqual(202, res["active_run_id"])

    def test_failed_and_skipped_and_not_triggered_and_draft_and_not_open(self):
        self.assertEqual(
            "FAILED",
            self._classify(
                workflow_runs=[
                    {
                        "id": 300,
                        "event": "pull_request",
                        "status": "completed",
                        "conclusion": "failure",
                        "head_sha": HEAD_SHA,
                        "created_at": "2026-12-07T08:00:10Z",
                        "updated_at": "2026-12-07T08:01:00Z",
                    }
                ]
            )["classification"],
        )
        self.assertEqual(
            "SKIPPED",
            self._classify(
                workflow_runs=[
                    {
                        "id": 301,
                        "event": "pull_request",
                        "status": "completed",
                        "conclusion": "skipped",
                        "head_sha": HEAD_SHA,
                        "created_at": "2026-12-07T08:00:10Z",
                        "updated_at": "2026-12-07T08:00:20Z",
                    }
                ]
            )["classification"],
        )
        not_trig = self._classify(
            issue_comments=[
                {
                    "id": 52,
                    "body": "Notes:\n/gemini review is not on line 1",
                    "created_at": "2026-12-07T08:01:00Z",
                }
            ]
        )
        self.assertEqual("NOT_TRIGGERED", not_trig["classification"])
        self.assertFalse(not_trig["already_triggered_on_head"])
        self.assertEqual("DRAFT", self._classify(pr=_pr_payload(draft=True))["classification"])
        self.assertEqual("NOT_OPEN", self._classify(pr=_pr_payload(state="closed"))["classification"])

    def test_has_findings_conflict_changes_requested_and_round_cap(self):
        reviews_3_commits = [
            {
                "id": 1,
                "user": {"login": "github-actions[bot]"},
                "state": "COMMENTED",
                "commit_id": OLD_SHA,
                "submitted_at": "2026-12-07T07:30:00Z",
            },
            {
                "id": 2,
                "user": {"login": "github-actions[bot]"},
                "state": "COMMENTED",
                "commit_id": MAIN_SHA,
                "submitted_at": "2026-12-07T07:45:00Z",
            },
            {
                "id": 3,
                "user": {"login": "github-actions[bot]"},
                "state": "COMMENTED",
                "commit_id": HEAD_SHA,
                "submitted_at": "2026-12-07T08:02:00Z",
            },
        ]
        findings = self._classify(
            reviews=reviews_3_commits,
            thread_nodes=[
                {
                    "id": "PRRT_1",
                    "isResolved": False,
                    "isOutdated": False,
                    "path": "a.py",
                    "line": 10,
                    "comments": {
                        "nodes": [
                            {
                                "url": "https://github.com/amazing-fish/demo/pull/12#discussion_r1",
                                "bodyText": "[🟠 High] bug here",
                                "author": {"login": "github-actions"},
                            }
                        ]
                    },
                }
            ],
        )
        self.assertEqual("HAS_FINDINGS", findings["classification"])
        self.assertEqual(1, findings["unresolved_threads_count"])
        self.assertEqual(2, findings["incremental_rounds_used"])
        self.assertTrue(findings["cap_reached"])

        conflict = self._classify(
            pr=_pr_payload(mergeable=False, mergeable_state="dirty"),
            reviews=reviews_3_commits[-1:],
        )
        self.assertEqual("CONFLICT", conflict["classification"])

        changes_req = self._classify(
            reviews=reviews_3_commits[-1:]
            + [
                {
                    "id": 9,
                    "user": {"login": "human-reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "submitted_at": "2026-12-07T08:03:00Z",
                }
            ]
        )
        self.assertEqual("CHANGES_REQUESTED", changes_req["classification"])
        self.assertEqual(["human-reviewer"], changes_req["changes_requested_by"])

        cleared = self._classify(
            reviews=reviews_3_commits[-1:]
            + [
                {
                    "id": 9,
                    "user": {"login": "human-reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "submitted_at": "2026-12-07T08:03:00Z",
                },
                {
                    "id": 10,
                    "user": {"login": "human-reviewer"},
                    "state": "APPROVED",
                    "submitted_at": "2026-12-07T08:04:00Z",
                },
            ]
        )
        self.assertEqual("PASSED", cleared["classification"])

    def test_stale_commit_id_after_head_time_and_unrelated_late_issue_comment_run(self):
        # Even if a review for OLD_SHA finished slightly after HEAD commit time, mismatched commit_id must not pass
        stale_late = self._classify(
            reviews=[
                {
                    "id": 11,
                    "user": {"login": "github-actions[bot]"},
                    "state": "COMMENTED",
                    "commit_id": OLD_SHA,
                    "submitted_at": "2026-12-07T08:05:00Z",
                }
            ],
            workflow_runs=[
                {
                    "id": 310,
                    "event": "pull_request",
                    "status": "completed",
                    "conclusion": "success",
                    "head_sha": HEAD_SHA,
                    "created_at": "2026-12-07T08:04:00Z",
                    "updated_at": "2026-12-07T08:05:10Z",
                }
            ],
        )
        self.assertEqual("SILENT_NOOP", stale_late["classification"])

        # Unrelated PR's issue_comment run 30 min after our trigger comment must not mark our PR IN_PROGRESS
        isolated = self._classify(
            reviews=[
                {
                    "id": 12,
                    "user": {"login": "github-actions[bot]"},
                    "state": "COMMENTED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": "2026-12-07T08:02:00Z",
                }
            ],
            issue_comments=[
                {
                    "id": 60,
                    "body": "/gemini review",
                    "created_at": "2026-12-07T08:00:30Z",
                    "html_url": "https://github.com/amazing-fish/demo/pull/12#issuecomment-60",
                }
            ],
            workflow_runs=[
                {
                    "id": 311,
                    "event": "issue_comment",
                    "status": "in_progress",
                    "conclusion": None,
                    "head_sha": MAIN_SHA,
                    "created_at": "2026-12-07T08:31:00Z",
                    "html_url": "https://github.com/amazing-fish/demo/actions/runs/311",
                }
            ],
        )
        self.assertEqual("PASSED", isolated["classification"])


class TriggerGeminiReviewTests(unittest.TestCase):
    def test_build_trigger_comment_body_puts_command_on_line_1(self):
        body = trigger_gemini_review.build_trigger_comment_body(
            focus="check\nmerge  gate",
            executor="Antigravity (devbox)",
        )
        lines = body.splitlines()
        self.assertEqual("/gemini review check merge gate", lines[0])
        self.assertEqual("执行者: Antigravity (devbox)", lines[2])

    def test_idempotency_guards_and_force_and_dispatch(self):
        base_state = {
            "repo": "amazing-fish/demo",
            "pr_number": 12,
            "head_sha": HEAD_SHA,
            "pr_url": "https://github.com/amazing-fish/demo/pull/12",
            "classification": "NOT_TRIGGERED",
            "already_triggered_on_head": False,
        }
        for cls_name, expected_action in (
            ("IN_PROGRESS", "already_in_progress"),
            ("PASSED", "already_reviewed"),
        ):
            state = {**base_state, "classification": cls_name}
            with patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=state):
                res = trigger_gemini_review.trigger_gemini_review(pr_number=12)
            self.assertFalse(res["triggered"])
            self.assertEqual(expected_action, res["action"])

        already = {
            **base_state,
            "already_triggered_on_head": True,
            "latest_trigger_comment_url": "https://github.com/amazing-fish/demo/pull/12#issuecomment-9",
        }
        with patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=already):
            res = trigger_gemini_review.trigger_gemini_review(pr_number=12)
        self.assertFalse(res["triggered"])
        self.assertEqual("already_triggered", res["action"])

        # dry-run does not post
        with (
            patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=base_state),
            patch.object(_gh_common, "gh_json") as mock_post,
        ):
            dry = trigger_gemini_review.trigger_gemini_review(
                pr_number=12, executor="Antigravity (devbox)", dry_run=True
            )
        mock_post.assert_not_called()
        self.assertEqual("would_comment", dry["action"])

        # force bypasses guard and posts dispatch
        with (
            patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=already),
            patch.object(_gh_common, "run_cmd") as mock_cmd,
        ):
            forced = trigger_gemini_review.trigger_gemini_review(
                pr_number=12, method="dispatch", focus="tests", force=True
            )
        self.assertTrue(forced["triggered"])
        self.assertEqual("dispatch", forced["method"])
        called_args = mock_cmd.call_args.args[0]
        self.assertIn("workflow", called_args)
        self.assertIn("pr_number=12", called_args)
        self.assertIn("additional_context=tests", called_args)


class GateAndMergePrTests(unittest.TestCase):
    def _passed_state(self, **overrides):
        state = {
            "repo": "amazing-fish/demo",
            "pr_number": 12,
            "pr_url": "https://github.com/amazing-fish/demo/pull/12",
            "state": "open",
            "draft": False,
            "base_sha": BASE_SHA,
            "head_sha": HEAD_SHA,
            "classification": "PASSED",
            "reason": "Landed review verified",
            "unresolved_threads_count": 0,
            "unresolved_threads": [],
            "mergeable": True,
            "mergeable_state": "clean",
        }
        state.update(overrides)
        return state

    def test_evaluate_merge_gates_rejects_short_sha_external_mismatch_noop_threads_mergeable(self):
        ok = gate_and_merge_pr.evaluate_merge_gates(
            review_state=self._passed_state(),
            expected_base=BASE_SHA,
            expected_head=HEAD_SHA,
            is_user_owned=True,
        )
        self.assertTrue(ok["passed"])

        cases = [
            ("short_sha", dict(review_state=self._passed_state(), expected_base=BASE_SHA, expected_head="abc1234", is_user_owned=True)),
            ("external_no_approval", dict(review_state=self._passed_state(), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=False)),
            ("external_half_approval", dict(review_state=self._passed_state(), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=False, allow_external=True, approved_by_human=False)),
            ("base_mismatch", dict(review_state=self._passed_state(base_sha=OLD_SHA), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
            ("head_mismatch", dict(review_state=self._passed_state(head_sha=OLD_SHA), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
            ("silent_noop", dict(review_state=self._passed_state(classification="SILENT_NOOP"), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
            ("unresolved_threads", dict(review_state=self._passed_state(unresolved_threads_count=1, unresolved_threads=[{"id": "1"}]), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
            ("mergeable_none", dict(review_state=self._passed_state(mergeable=None, mergeable_state="unknown"), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
            ("mergeable_false", dict(review_state=self._passed_state(mergeable=False, mergeable_state="dirty"), expected_base=BASE_SHA, expected_head=HEAD_SHA, is_user_owned=True)),
        ]
        for label, kwargs in cases:
            with self.subTest(case=label):
                res = gate_and_merge_pr.evaluate_merge_gates(**kwargs)
                self.assertFalse(res["passed"])
                self.assertTrue(res["failed_gates"])

    def test_check_only_and_atomic_merge_and_ff_sync(self):
        state = self._passed_state()

        def fake_gh_json(args, *, cwd=None, timeout=60):
            if args == ["api", "user"]:
                return {"login": "amazing-fish"}
            if args == ["api", "repos/amazing-fish/demo/pulls/12"]:
                return {"merged": True, "merge_commit_sha": MERGE_SHA}
            if args[:2] == ["repo", "view"]:
                return {"defaultBranchRef": {"name": "main"}}
            raise AssertionError(f"Unexpected gh_json: {args}")

        with (
            patch.object(_gh_common, "gh_json", side_effect=fake_gh_json),
            patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=state),
            patch.object(_gh_common, "run_cmd") as mock_run,
        ):
            chk = gate_and_merge_pr.gate_and_merge_pr(
                pr_number=12,
                expected_base=BASE_SHA,
                expected_head=HEAD_SHA,
                repo="amazing-fish/demo",
                check_only=True,
            )
            self.assertTrue(chk["passed"])
            self.assertFalse(chk["merged"])
            mock_run.assert_not_called()

        with tempfile.TemporaryDirectory() as tmpdir:
            cmds = []

            def fake_run_cmd(args, *, cwd=None, check=True, timeout=60):
                cmds.append(args)
                if args[:3] == ["git", "rev-parse", "--show-toplevel"]:
                    return subprocess.CompletedProcess(args, 0, f"{tmpdir}\n", "")
                if args[:3] == ["git", "status", "--porcelain"]:
                    return subprocess.CompletedProcess(args, 0, "", "")
                if args[:3] == ["git", "rev-parse", "HEAD"]:
                    return subprocess.CompletedProcess(args, 0, f"{MERGE_SHA}\n", "")
                return subprocess.CompletedProcess(args, 0, "", "")

            with (
                patch.object(_gh_common, "gh_json", side_effect=fake_gh_json),
                patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=state),
                patch.object(_gh_common, "run_cmd", side_effect=fake_run_cmd),
            ):
                merged = gate_and_merge_pr.gate_and_merge_pr(
                    pr_number=12,
                    expected_base=BASE_SHA,
                    expected_head=HEAD_SHA,
                    repo="amazing-fish/demo",
                    delete_branch=True,
                    sync_local=True,
                    repo_dir=tmpdir,
                )

            self.assertTrue(merged["merged"])
            self.assertEqual(
                f"https://github.com/amazing-fish/demo/commit/{MERGE_SHA}",
                merged["merge_commit_url"],
            )
            self.assertEqual(MERGE_SHA, merged["local_sync"]["local_head_sha"])
            merge_invocations = [c for c in cmds if c[:3] == ["gh", "pr", "merge"]]
            self.assertEqual(1, len(merge_invocations))
            merge_cmd = merge_invocations[0]
            self.assertIn("--match-head-commit", merge_cmd)
            self.assertIn(HEAD_SHA, merge_cmd)
            self.assertNotIn("--admin", merge_cmd)
            self.assertNotIn("--auto", merge_cmd)
            self.assertTrue(any(c[:3] == ["git", "merge", "--ff-only"] for c in cmds))
            self.assertFalse(any("reset" in c for c in cmds))

    def test_dirty_tree_aborts_before_merge_when_sync_local_enabled(self):
        state = self._passed_state()

        def fake_gh_json(args, *, cwd=None, timeout=60):
            if args == ["api", "user"]:
                return {"login": "amazing-fish"}
            raise AssertionError(f"Unexpected gh_json: {args}")

        with tempfile.TemporaryDirectory() as tmpdir:
            cmds = []

            def fake_run_cmd(args, *, cwd=None, check=True, timeout=60):
                cmds.append(args)
                if args[:3] == ["git", "rev-parse", "--show-toplevel"]:
                    return subprocess.CompletedProcess(args, 0, f"{tmpdir}\n", "")
                if args[:3] == ["git", "status", "--porcelain"]:
                    return subprocess.CompletedProcess(args, 0, " M dirty.txt\n", "")
                raise AssertionError(f"Unexpected cmd after dirty check: {args}")

            with (
                patch.object(_gh_common, "gh_json", side_effect=fake_gh_json),
                patch.object(check_pr_review_state, "inspect_pr_review_state", return_value=state),
                patch.object(_gh_common, "run_cmd", side_effect=fake_run_cmd),
            ):
                with self.assertRaisesRegex(ValueError, "working tree is dirty"):
                    gate_and_merge_pr.gate_and_merge_pr(
                        pr_number=12,
                        expected_base=BASE_SHA,
                        expected_head=HEAD_SHA,
                        repo="amazing-fish/demo",
                        sync_local=True,
                        repo_dir=tmpdir,
                    )

            self.assertFalse(any(c[:3] == ["gh", "pr", "merge"] for c in cmds))


class BootstrapGeminiReviewTests(unittest.TestCase):
    def test_bundled_assets_match_repository_templates_byte_for_byte(self):
        self.assertEqual(
            (ROOT / ".github" / "workflows" / "gemini-review.yml").read_bytes(),
            (ASSETS_DIR / "gemini-review.yml").read_bytes(),
        )
        self.assertEqual(
            (ROOT / ".gemini" / "commands" / "repo-pr-review.toml").read_bytes(),
            (ASSETS_DIR / "repo-pr-review.toml").read_bytes(),
        )

    def test_dry_run_scaffold_overwrite_and_manual_secret_check(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "new-repo"
            dry = bootstrap_gemini_review.bootstrap_gemini_review(repo_dir=target, dry_run=True)
            self.assertFalse(target.exists())
            self.assertEqual({"would_write"}, {f["status"] for f in dry["files"]})

            written = bootstrap_gemini_review.bootstrap_gemini_review(repo_dir=target)
            self.assertEqual({"written"}, {f["status"] for f in written["files"]})
            self.assertTrue((target / ".github" / "workflows" / "gemini-review.yml").is_file())
            self.assertTrue((target / ".gemini" / "commands" / "repo-pr-review.toml").is_file())

            with self.assertRaises(FileExistsError):
                bootstrap_gemini_review.bootstrap_gemini_review(repo_dir=target)

            overwritten = bootstrap_gemini_review.bootstrap_gemini_review(
                repo_dir=target, overwrite=True
            )
            self.assertEqual({"overwritten"}, {f["status"] for f in overwritten["files"]})

            with patch.object(_gh_common, "gh_json", return_value=[]) as mock_gh:
                sec = bootstrap_gemini_review.bootstrap_gemini_review(
                    repo_dir=target,
                    repo="amazing-fish/demo",
                    overwrite=True,
                    check_secret=True,
                )
            mock_gh.assert_called_once_with(
                ["secret", "list", "-R", "amazing-fish/demo", "--json", "name"],
                cwd=target.resolve(),
            )
            self.assertEqual("missing", sec["secret_check"]["status"])
            self.assertTrue(sec["secret_check"]["manual_setup_required"])
            self.assertIn("Repository Settings", sec["secret_check"]["guidance"])


if __name__ == "__main__":
    unittest.main()
