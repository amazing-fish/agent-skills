import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "report-for-human"
SCRIPTS = SKILL / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import render_report  # noqa: E402
import validate_report  # noqa: E402


class ReportConcisenessTests(unittest.TestCase):
    def _load_example(self, mode: str) -> dict:
        return json.loads((SKILL / "examples" / f"{mode}.example.json").read_text(encoding="utf-8"))

    def test_all_three_examples_pass_strict_concise_with_zero_warnings(self):
        for mode in ("approval", "handoff", "briefing"):
            with self.subTest(mode=mode):
                data = self._load_example(mode)
                html_out = render_report.render_report(data, mode)
                errors, warnings = validate_report.validate_html(
                    html_out, expected_mode=mode, strict_concise=True
                )
                self.assertEqual(errors, [])
                self.assertEqual(warnings, [])

    def test_over_budget_decision_fields_warn_by_default_and_fail_in_strict_mode(self):
        data = self._load_example("handoff")
        data["meta"]["report_subtitle"] = "超长副标题" * 30
        data["steps"][0]["description"] = "超长步骤说明" * 20
        data["kpis"][0]["subtext"] = "超长KPI副文" * 12
        data["conflicts"] = {"has_conflicts": False, "summary": "无冲突但仍然写了一大段背景复述" * 10, "items": []}
        html_out = render_report.render_report(data, "handoff")

        errors, warnings = validate_report.validate_html(html_out, expected_mode="handoff")
        self.assertEqual(errors, [])
        self.assertTrue(any("[简明度]" in w for w in warnings), warnings)
        joined = " ".join(warnings)
        for key in ("meta.report_subtitle", "steps[1].description", "kpis[1].subtext", "conflicts.summary"):
            self.assertIn(key, joined)

        strict_errors, _ = validate_report.validate_html(
            html_out, expected_mode="handoff", strict_concise=True
        )
        self.assertTrue(any("[简明度]" in e for e in strict_errors), strict_errors)

    def test_cross_section_mece_duplication_emits_warning(self):
        data = self._load_example("handoff")
        dup = "本轮已完成锁屏拦截与预算隔离修复并同步主干基线等待真机核验"
        data["steps"][1]["description"] = f"{dup}。"
        data["prs"][0]["summary"] = f"{dup}，其余保持不变。"
        html_out = render_report.render_report(data, "handoff")

        errors, warnings = validate_report.validate_html(html_out, expected_mode="handoff")
        self.assertEqual(errors, [])
        self.assertTrue(any("[MECE去重]" in w and "steps/prs" in w for w in warnings), warnings)

    def test_technical_noise_in_top_prose_warns_but_tab3_prompt_and_inventory_do_not(self):
        data = self._load_example("briefing")
        # Technical syntax in Tab 3 prompt and Tab 2 inventory.details is expected and allowed.
        data["prompt"]["modules"][0]["prompt_text"] = (
            "运行 ```bash\npython run.py --device hdc:123 --authorize account_state\n``` 并回复 #issuecomment-999"
        )
        data["inventory"][0]["details"] = "<p>参考 <code>--device hdc:123 --authorize account_state</code></p>"
        clean_html = render_report.render_report(data, "briefing")
        errors, warnings = validate_report.validate_html(clean_html, expected_mode="briefing", strict_concise=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

        # Same technical noise leaked into top-level decision prose must warn.
        noisy = copy.deepcopy(data)
        noisy["gaps"][0]["blocker"] = "执行 --device hdc:123 --authorize account_state 见 #issuecomment-999 ```sh```"
        noisy_html = render_report.render_report(noisy, "briefing")
        errors, warnings = validate_report.validate_html(noisy_html, expected_mode="briefing")
        self.assertEqual(errors, [])
        self.assertTrue(
            any("[通俗表达]" in w and "代码块" in w and "原始评论锚点" in w and "连续CLI参数" in w for w in warnings),
            warnings,
        )

        eq_noisy = copy.deepcopy(data)
        eq_noisy["gaps"][0]["blocker"] = "执行 --mode=handoff --strict-concise=true 失败"
        eq_html = render_report.render_report(eq_noisy, "briefing")
        eq_errors, eq_warnings = validate_report.validate_html(eq_html, expected_mode="briefing")
        self.assertEqual(eq_errors, [])
        self.assertTrue(any("[通俗表达]" in w and "连续CLI参数" in w for w in eq_warnings), eq_warnings)

    def test_clean_handoff_conflict_banner_renders_compact_strip_and_cli_strict_flag(self):
        data = self._load_example("handoff")
        data["conflicts"] = {"has_conflicts": False, "summary": "无合并冲突，审查已全部通过。", "items": []}
        html_out = render_report.render_report(data, "handoff")
        self.assertIn('class="conflict-banner is-clean is-compact"', html_out)
        self.assertIn('data-rfh-role="conflict-banner"', html_out)
        self.assertIn('<span class="conflict-badge">零冲突</span>', html_out)

        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "clean.html"
            out_path.write_text(html_out, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "validate_report.py"), str(out_path), "--mode", "handoff", "--strict-concise"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
