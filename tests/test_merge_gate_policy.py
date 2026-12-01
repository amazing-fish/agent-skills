from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = (
    ROOT / "skills" / "execute-github-issue-pr-workflow" / "SKILL.md"
)
MERGE_GATE_HEADING = "## Gate merge or staging"
MERGE_GATE_POLICIES = {
    "review_gates_cannot_be_bypassed": (
        "Never merge a PR before all merge gates pass for the current HEAD. "
        "A timer or auto-merge setting cannot bypass this boundary."
    ),
    "default_direct_merge_after_gates_pass": (
        "In default mode for a user-owned repository, once all merge gates pass "
        "with no confirmed medium-or-higher risk or unresolved decision, merge "
        "the PR directly without waiting for an extra human merge-approval turn."
    ),
    "manual_approval_mode_preserves_sha_gate": (
        "When manual merge approval is explicitly requested, or when a blocking "
        "risk, conflict, or unresolved decision requires human review, present "
        "the report for the current base and HEAD and request approval naming "
        "that PR, base SHA, and HEAD SHA; any base or HEAD change invalidates "
        "the report and approval. Merge only in a later user turn."
    ),
    "automatic_staging_never_authorizes_merge": (
        "Automatic staging never authorizes merging."
    ),
    "merge_uses_verified_shas": (
        "require base and HEAD to equal the verified and reported SHAs"
    ),
    "merge_binds_head_commit_atomically": (
        "pass `--match-head-commit <HEAD_SHA>`"
    ),
    "unresolved_thread_fails_precheck": (
        "fail the precheck if any review thread remains unresolved."
    ),
    "protection_and_force_push_cannot_be_bypassed": (
        "Never bypass protection or force-push."
    ),
}


def _section(markdown, heading):
    marker = f"{heading}\n"
    if marker not in markdown:
        raise ValueError(f"Missing section: {heading}")
    section = markdown.split(marker, 1)[1]
    next_heading = section.find("\n## ")
    if next_heading != -1:
        section = section[:next_heading]
    return section


def _missing_merge_gate_policies(markdown):
    gate = _section(markdown, MERGE_GATE_HEADING)
    return {
        name
        for name, policy in MERGE_GATE_POLICIES.items()
        if policy not in gate
    }


class MergeGatePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL_PATH.read_text(encoding="utf-8")

    def test_merge_gate_policies_are_in_merge_gate(self):
        self.assertEqual(set(), _missing_merge_gate_policies(self.skill))

    def test_deleting_each_merge_gate_policy_is_detected(self):
        gate = _section(self.skill, MERGE_GATE_HEADING)
        for name, policy in MERGE_GATE_POLICIES.items():
            with self.subTest(policy=name):
                self.assertIn(policy, gate)
                mutated = self.skill.replace(policy, "", 1)
                self.assertIn(name, _missing_merge_gate_policies(mutated))


if __name__ == "__main__":
    unittest.main()
