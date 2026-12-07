import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / "skills" / "execute-github-issue-pr-workflow"


def _load_workflow_bundle():
    skill = (WORKFLOW_DIR / "SKILL.md").read_text(encoding="utf-8")
    refs = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((WORKFLOW_DIR / "references").glob("*.md"))
    }
    assets = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((WORKFLOW_DIR / "assets").glob("*"))
    }
    scripts = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((WORKFLOW_DIR / "scripts").glob("*.py"))
    }
    combined_docs = "\n\n".join([skill, *refs.values()])
    combined_all = "\n\n".join([combined_docs, *assets.values()])
    return skill, refs, assets, scripts, combined_docs, combined_all


def _routing_case_tuple(case):
    return (
        case["parent"],
        case["optimizer_mode"],
        case["preflight_status"],
        case["independent_child"],
        case["implementation_authorized"],
        case["parent_continues"],
        case["generated_prompt_grants_authority"],
    )


def _parse_markdown_table_rows(markdown, expected_ids, *, column_count):
    expected_ids = set(expected_ids)
    observed = {}

    for line in markdown.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != column_count or not cells[0].startswith("`"):
            continue
        case_id = cells[0].strip("`")
        if case_id not in expected_ids:
            continue
        if case_id in observed:
            raise ValueError(
                f"Duplicate {column_count}-column row for {case_id}"
            )
        observed[case_id] = tuple(cell.strip("`") for cell in cells[1:])

    return observed


def _parse_routing_contract(workflow, optimizer, expected_ids):
    parent_names = {
        "workflow": "execute-github-issue-pr-workflow",
        "optimizer": "optimize-prompt",
    }
    child_modes = {"independent": True, "no_child": False}
    authority_states = {"authorized": True, "not_authorized": False}
    outcomes = {"continue": True, "stop": False}
    prompt_grants_authority = not (
        "neither the generated prompt nor the child output can add"
        in workflow.lower()
        and "child output cannot grant" in optimizer.lower()
    )
    observed = {}

    rows = _parse_markdown_table_rows(
        workflow,
        expected_ids,
        column_count=6,
    )
    for case_id, cells in rows.items():
        route = cells[1].split("/")
        if len(route) != 3:
            raise ValueError(f"Unexpected route shape for {case_id}")
        observed[case_id] = (
            parent_names[route[0]],
            route[1],
            cells[2],
            child_modes[route[2]],
            authority_states[cells[3]],
            outcomes[cells[4]],
            prompt_grants_authority,
        )

    return observed


class SkillPolicyTests(unittest.TestCase):
    def test_optimize_prompt_preserves_grounding_and_outcome_boundaries(self):
        skill = (
            ROOT / "skills" / "optimize-prompt" / "SKILL.md"
        ).read_text(encoding="utf-8")
        for required_policy in (
            "source-only mode",
            "context-grounded mode",
            "never complete the downstream deliverable",
            "require a separate follow-up before execution",
            "Never continue from the optimized prompt into execution",
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, skill)

    def test_workflow_progressive_disclosure_and_scripts_wiring(self):
        skill, refs, assets, scripts, _, _ = _load_workflow_bundle()
        self.assertLess(len(skill.split()), 1600)
        for ref_name in (
            "references/goal-prompt-preflight.md",
            "references/bootstrap-gemini-review.md",
            "references/review-timer-protocol.md",
            "references/review-timer-contract.json",
        ):
            with self.subTest(ref_name=ref_name):
                self.assertIn(ref_name, skill)
        self.assertIn("goal-prompt-preflight.md", refs)
        self.assertIn("bootstrap-gemini-review.md", refs)
        self.assertIn("review-timer-protocol.md", refs)
        self.assertIn("gemini-review.yml", assets)
        self.assertIn("repo-pr-review.toml", assets)
        for script_name in (
            "inspect_repo_context.py",
            "bootstrap_gemini_review.py",
            "check_pr_review_state.py",
            "trigger_gemini_review.py",
            "resolve_review_timer.py",
            "gate_and_merge_pr.py",
        ):
            with self.subTest(script_name=script_name):
                self.assertIn(script_name, scripts)
                self.assertIn(f"scripts/{script_name}", skill)
        self.assertNotIn("sync global installed skills", skill.lower())

    def test_goal_prompt_preflight_preserves_optional_authorization_and_fallback_boundaries(self):
        skill, refs, _, _, combined_docs, _ = _load_workflow_bundle()
        self.assertIn("references/goal-prompt-preflight.md", skill)
        preflight_doc = refs["goal-prompt-preflight.md"]
        for required_policy in (
            "Only enable this preflight when",
            "Skip this preflight for a simple, well-bounded Issue",
            "Do not provide the main Agent's expected solution",
            "remain read-only",
            "does not establish facts or grant authorization",
            "single-Agent fallback",
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, preflight_doc)
                self.assertIn(required_policy, combined_docs)

    def test_goal_prompt_routing_contract_spans_workflow_optimizer_and_readme(self):
        skill, _, _, _, combined_docs, _ = _load_workflow_bundle()
        optimizer = (
            ROOT / "skills" / "optimize-prompt" / "SKILL.md"
        ).read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cases = json.loads(
            (
                ROOT / "tests" / "fixtures" / "goal_prompt_routing_cases.json"
            ).read_text(encoding="utf-8")
        )

        expected_cases = {case["id"]: _routing_case_tuple(case) for case in cases}
        observed_cases = _parse_routing_contract(
            combined_docs,
            optimizer,
            expected_cases.keys(),
        )
        self.assertEqual(expected_cases, observed_cases)

        self.assertIn("goal-prompt preflight: used|skipped|fallback", skill)
        for required_policy in (
            "The parent workflow owns routing",
            "must not replace the workflow's final delivery",
            "emit `goal-prompt preflight:` followed by exactly one of `used`, `skipped`, or `fallback`",
        ):
            with self.subTest(workflow_policy=required_policy):
                self.assertIn(required_policy, combined_docs)

        for required_policy in (
            "Standalone invocation",
            "Orchestrated child invocation",
            "separate-follow-up requirement does not transfer to the parent workflow",
        ):
            with self.subTest(optimizer_policy=required_policy):
                self.assertIn(required_policy, optimizer)

        for required_policy in (
            "standalone prompt optimization",
            "workflow-owned preflight",
            "original user request",
        ):
            with self.subTest(readme_policy=required_policy):
                self.assertIn(required_policy, readme)

    def test_goal_prompt_routing_contract_detects_outcome_reversals(self):
        _, refs, _, _, _, _ = _load_workflow_bundle()
        preflight_doc = refs["goal-prompt-preflight.md"]
        optimizer = (
            ROOT / "skills" / "optimize-prompt" / "SKILL.md"
        ).read_text(encoding="utf-8")
        cases = json.loads(
            (
                ROOT / "tests" / "fixtures" / "goal_prompt_routing_cases.json"
            ).read_text(encoding="utf-8")
        )
        expected_cases = {case["id"]: _routing_case_tuple(case) for case in cases}

        mutations = (
            ("`authorized` | `continue` |", "`authorized` | `stop` |"),
            ("`not_authorized` | `stop` |", "`not_authorized` | `continue` |"),
        )
        for original, replacement in mutations:
            with self.subTest(replacement=replacement):
                mutated = preflight_doc.replace(original, replacement, 1)
                self.assertNotEqual(preflight_doc, mutated)
                self.assertNotEqual(
                    expected_cases,
                    _parse_routing_contract(
                        mutated,
                        optimizer,
                        expected_cases.keys(),
                    ),
                )

    def test_markdown_table_parser_uses_explicit_column_count(self):
        markdown = """
| Case | A | B | C | D |
| --- | --- | --- | --- | --- |
| `shared_case` | `one` | `two` | `three` | `four` |

| Case | A | B | C | D | E |
| --- | --- | --- | --- | --- | --- |
| `shared_case` | `one` | `two` | `three` | `four` | `five` |
"""
        self.assertEqual(
            {"shared_case": ("one", "two", "three", "four")},
            _parse_markdown_table_rows(
                markdown,
                {"shared_case"},
                column_count=5,
            ),
        )
        self.assertEqual(
            {"shared_case": ("one", "two", "three", "four", "five")},
            _parse_markdown_table_rows(
                markdown,
                {"shared_case"},
                column_count=6,
            ),
        )

    def test_review_timer_contract_is_packaged_with_skill(self):
        skill, refs, _, _, combined_docs, _ = _load_workflow_bundle()
        contract_path = WORKFLOW_DIR / "references" / "review-timer-contract.json"
        cases = json.loads(contract_path.read_text(encoding="utf-8"))
        self.assertFalse(
            (ROOT / "tests" / "fixtures" / "review_timer_cases.json").exists()
        )
        self.assertEqual(len(cases), len({case["id"] for case in cases}))
        for case in cases:
            self.assertEqual(
                {
                    "id",
                    "surface",
                    "evidence",
                    "schedule_basis",
                    "outcome",
                    "max_retries",
                    "successor_on_cleanup_ok",
                    "successor_on_cleanup_fail",
                },
                set(case),
            )
        self.assertIn("[the review timer contract](references/review-timer-contract.json)", skill)
        self.assertIn("[review-timer-protocol.md](references/review-timer-protocol.md)", skill)
        timer_doc = refs["review-timer-protocol.md"]
        for required_policy in (
            "scripts/resolve_review_timer.py",
            "one bounded Stage 1 non-polling wait",
            "use a heartbeat attached to the current thread",
            "derive `BYHOUR`, `BYMINUTE`, `BYSECOND`, and `BYDAY` from `target_at_utc` in UTC",
            "Never copy the user's local wall-clock fields into the RRULE.",
            "do not fall back to local wall-clock fields",
            "differs from `target_at_utc` by at most 60 seconds",
            "delete that exact timer immediately",
            "max_retries = 1",
            "stop_pending",
            "target local time, target time zone, and verified next run",
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, timer_doc)
                self.assertIn(required_policy, combined_docs)

    def test_review_timer_summary_and_refresh_post_action_are_single_sourced(self):
        skill, refs, _, _, _, _ = _load_workflow_bundle()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        review_section = skill.split("## Check AI Review efficiently", 1)[1].split(
            "## Resolve findings", 1
        )[0]
        branch_lines = {
            label: next(
                line.strip()
                for line in review_section.splitlines()
                if f"**`{label}`" in line
            )
            for label in (
                "PASSED",
                "IN_PROGRESS",
                "NOT_TRIGGERED",
                "HAS_FINDINGS",
            )
        }

        expected_branch_policies = {
            "PASSED": ("Stop waiting", "merge gating"),
            "IN_PROGRESS": ("Do not re-trigger", "gh run watch"),
            "NOT_TRIGGERED": ("Diagnose job logs", "trigger_gemini_review.py"),
            "HAS_FINDINGS": ("2-incremental-round cap", "new HEAD"),
        }
        for label, required_fragments in expected_branch_policies.items():
            with self.subTest(branch=label):
                for fragment in required_fragments:
                    self.assertIn(fragment, branch_lines[label])
                self.assertNotIn("RRULE", branch_lines[label])

        self.assertIn("references/review-timer-protocol.md", review_section)
        self.assertIn("max_retries = 1", refs["review-timer-protocol.md"])

        timer_summary = next(
            line
            for line in readme.splitlines()
            if line.startswith("- 评审节拍：")
        )
        for required_summary in (
            "3+3+4+5 分钟",
            "第 3、6、10、15 分钟",
            "一次性定时器",
            "触发后刷新一次",
            "目标本地时间",
            "目标时区",
            "已核验 next run",
            "cleanup_pending",
            "单次有界 Stage 1",
            "[workflow Skill](skills/execute-github-issue-pr-workflow/SKILL.md)",
            "为事实来源",
        ):
            with self.subTest(required_summary=required_summary):
                self.assertIn(required_summary, timer_summary)

    def test_workflow_excludes_codex_and_coderabbit_and_requires_executor_and_gemini_review(self):
        _, _, _, scripts, combined_docs, combined_all = _load_workflow_bundle()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        workflow_readme_section = readme.split("### execute-github-issue-pr-workflow", 1)[1].split("### ", 1)[0]
        for corpus in (combined_all, *scripts.values(), workflow_readme_section):
            self.assertNotIn("codex", corpus.lower())
            self.assertNotIn("coderabbit", corpus.lower())
        for required_policy in (
            "执行者",
            "neon",
            "氖基米",
            "carbon",
            "碳基米",
            "Gemini PR Review",
            "/gemini review",
            "gh run watch",
            'state != "PENDING"',
            "Bootstrap Gemini PR Review for unconfigured repositories",
            "Manual `GEMINI_API_KEY` by default",
            "Verify review landed on PR",
            "gemini-4-hydrogen",
            'thinkingLevel: "MEDIUM"',
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, combined_all)
        self.assertIn("默认 `GEMINI_API_KEY` 非自动配置", workflow_readme_section)
        self.assertIn("gemini-4-hydrogen", workflow_readme_section)

    def test_workflow_drops_remote_github_actions_ci_and_verifies_locally(self):
        self.assertFalse((ROOT / ".github" / "workflows" / "tests.yml").exists())
        skill, _, _, _, _, _ = _load_workflow_bundle()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("does not rely on or require remote GitHub Actions CI", skill)
        self.assertNotIn("required CI checks", skill)
        self.assertIn("不依赖远端 GitHub Actions CI", readme)
        self.assertNotIn("GitHub Actions CI 强制执行", readme)

    def test_github_diff_policy_is_links_only(self):
        skill = (
            ROOT / "skills" / "report-for-human" / "SKILL.md"
        ).read_text(encoding="utf-8") + (ROOT / "skills" / "report-for-human" / "references" / "pr-review.md").read_text(encoding="utf-8")
        self.assertIn(
            "一律不在 HTML 中复制 raw diff、patch 或 diff hunk",
            skill,
        )

    def test_independent_review_preserves_read_only_and_fallback_boundaries(self):
        skill = (
            ROOT / "skills" / "report-for-human" / "SKILL.md"
        ).read_text(encoding="utf-8") + (ROOT / "skills" / "report-for-human" / "references" / "pr-review.md").read_text(encoding="utf-8")
        for required_policy in (
            "不要提供主 Agent 的预期结论",
            "只读",
            "不修改产品代码",
            "单 Agent 回退",
            "validate_independent_review.py",
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, skill)

    def test_workflow_enforces_first_principles_triage_and_bounded_incremental_rounds(
        self,
    ):
        skill, _, _, _, _, _ = _load_workflow_bundle()
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        resolve_section = skill.split("## Resolve findings", 1)[1].split(
            "## Gate merge or staging",
            1,
        )[0]

        for required_policy in (
            "first principles",
            "0 Blocker/Critical/Major",
            "cross-machine test flakiness",
            "Never silently dismiss security boundaries, data corruption, public-contract violations, or unverified Major/Critical findings.",
            "Piggyback only",
            "Dismiss with rationale",
            "explicitly disclose dismissed low-risk items in `report-for-human`",
            "at most 2 incremental review/fix rounds",
            "Hard-blocking residuals",
            "verified or unverified `Critical`",
            "unverified Major",
            "keep the blocking thread unresolved and the PR marked blocked",
            "Verified non-hard-blocking Major residuals",
            "new follow-up Issue",
            "instead of endlessly patching or silently halting",
            "Non-blocking Minor/Nit/Trivial residuals",
            "do not open a follow-up Issue",
        ):
            with self.subTest(workflow_policy=required_policy):
                self.assertIn(required_policy, resolve_section)

        self.assertIn(
            "Decouple independent low-risk gate-passed PRs from unrelated strategic/operational decisions",
            skill,
        )

        for required_readme in (
            "按第一性原理评估",
            "非阻塞 Minor/Nit",
            "最多执行 2 轮增量 Review",
            "新建独立跟踪 Issue",
            "已验证或未验证 `Critical`",
            "0 Blocker/Critical/Major",
        ):
            with self.subTest(readme_policy=required_readme):
                self.assertIn(required_readme, readme)


if __name__ == "__main__":
    unittest.main()
