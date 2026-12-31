from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "skills" / "work-machine-bridge"


class WorkMachineBridgePolicyTests(unittest.TestCase):
    def setUp(self):
        self.skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.prompt_patterns = (
            SKILL_ROOT / "references" / "prompt-patterns.md"
        ).read_text(encoding="utf-8")
        self.briefing_templates = (
            SKILL_ROOT / "references" / "briefing-templates.md"
        ).read_text(encoding="utf-8")
        self.agent_metadata = (
            SKILL_ROOT / "agents" / "openai.yaml"
        ).read_text(encoding="utf-8")
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_package_contains_only_required_skill_files(self):
        files = {
            path.relative_to(SKILL_ROOT).as_posix()
            for path in SKILL_ROOT.rglob("*")
            if path.is_file()
        }
        self.assertEqual(
            {
                "SKILL.md",
                "agents/openai.yaml",
                "references/prompt-patterns.md",
                "references/briefing-templates.md",
            },
            files,
        )

    def test_frontmatter_line_budget_and_relative_links(self):
        match = re.match(r"^---\n(.*?)\n---\n", self.skill, re.S)
        self.assertIsNotNone(match, "SKILL.md must start with YAML frontmatter")
        frontmatter = {}
        for line in match.group(1).splitlines():
            self.assertIn(":", line)
            key, value = line.split(":", 1)
            frontmatter[key.strip()] = value.strip()
        self.assertEqual("work-machine-bridge", frontmatter.get("name"))
        self.assertTrue(frontmatter.get("description"))

        self.assertLessEqual(len(self.skill.splitlines()), 100)

        for _, target in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", self.skill):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            resolved = (SKILL_ROOT / target.split("#", 1)[0]).resolve()
            with self.subTest(target=target):
                self.assertTrue(resolved.exists(), f"Broken relative link: {target}")

    def test_core_structure_and_routing_preserved(self):
        for marker in ("【续跑指令】", "【新开会话】"):
            self.assertIn(marker, self.skill)
            self.assertIn(marker, self.prompt_patterns)

        for template_heading in (
            "## 一、模板 A：",
            "## 二、模板 B：",
            "## 三、模板 C：",
            "## 四、模板 D：",
            "## 五、模板 E：",
            "## 六、模板 F：",
            "## 七、模板 G：",
            "## 八、模板 H：",
        ):
            with self.subTest(template_heading=template_heading):
                self.assertIn(template_heading, self.prompt_patterns)

        for section_marker in (
            "## 零、收包打假 8 项必查清单与转场冗余熔断",
            "阶段转场 3 分钟冗余熔断（YAGNI / ROI 审计）",
            "## 二、去黑话与决策表达 8 条自检清单",
        ):
            with self.subTest(section_marker=section_marker):
                self.assertIn(section_marker, self.briefing_templates)

    def test_four_p0_p1_guardrails_present(self):
        combined = "\n".join(
            (self.skill, self.prompt_patterns, self.briefing_templates)
        )
        for required_phrase in (
            "≤3–5 个文件",
            "≤1–3 次工具调用",
            "grep -r",
            "脱敏取材自真实历史",
            "语义容器 ID / 结构键锚定",
            "删减/退订/下线工具或接口前必查历史运行实证",
            "离线测试端口硬隔离",
            "必须在建立本机调试端口或内网端点连接之前完成",
            "多步骤长链路技能编排范式",
            "慢会话耗时溯源变体",
            "parentSession",
        ):
            with self.subTest(required_phrase=required_phrase):
                self.assertIn(required_phrase, combined)

    def test_no_private_hardcoded_ports_or_project_leaks(self):
        forbidden_patterns = (
            r"\b9223\b",
            r"slice\(0,4\)",
            r"\b167/167\b",
            r"\b1,600\b",
            r"\b1,429\b",
            r"\.huawei\.com",
            r"\.corp\.",
        )
        docs = {
            "SKILL.md": self.skill,
            "references/prompt-patterns.md": self.prompt_patterns,
            "references/briefing-templates.md": self.briefing_templates,
        }
        for name, text in docs.items():
            for pattern in forbidden_patterns:
                with self.subTest(file=name, pattern=pattern):
                    self.assertIsNone(
                        re.search(pattern, text),
                        f"Forbidden pattern {pattern} found in {name}",
                    )

    def test_markdown_tables_and_code_fences_valid(self):
        docs = {
            "SKILL.md": self.skill,
            "references/prompt-patterns.md": self.prompt_patterns,
            "references/briefing-templates.md": self.briefing_templates,
        }
        for name, text in docs.items():
            lines = text.splitlines()
            open_fence = None
            for idx, line in enumerate(lines, 1):
                if line.startswith("|") and line.endswith("|"):
                    cols = len(line.split("|")) - 2
                    if idx > 1 and lines[idx - 2].startswith("|") and lines[idx - 2].endswith("|"):
                        prev_cols = len(lines[idx - 2].split("|")) - 2
                        self.assertEqual(
                            prev_cols,
                            cols,
                            f"Table column mismatch at {name}:{idx}",
                        )
                fence_match = re.match(r"^(`{3,})", line)
                if fence_match:
                    ticks = len(fence_match.group(1))
                    if open_fence is None:
                        open_fence = (ticks, idx)
                    elif ticks == open_fence[0] and line.strip() == "`" * ticks:
                        open_fence = None
            self.assertIsNone(open_fence, f"Unclosed code fence in {name}: {open_fence}")

    def test_agent_metadata_and_readme_index(self):
        for required_metadata in (
            'display_name: "Work Machine Bridge"',
            'short_description: "Bridge strong main agent with isolated work-machine agent"',
            "Use $work-machine-bridge",
        ):
            with self.subTest(required_metadata=required_metadata):
                self.assertIn(required_metadata, self.agent_metadata)

        self.assertIn("### work-machine-bridge", self.readme)
        self.assertIn(
            "[skills/work-machine-bridge/SKILL.md](skills/work-machine-bridge/SKILL.md)",
            self.readme,
        )


if __name__ == "__main__":
    unittest.main()
