# report-for-human@v2.1.0 数据契约与结构规范

`report-for-human@v2.1.0` 仅支持三类单文件交互式 HTML 汇报，均由 `scripts/render_report.py --mode <approval|handoff|briefing> --input <data.json> --output <report.html>` 渲染，并经 `scripts/validate_report.py` 强制校验。彻底废止旧版静态对比/运维长表格式。

## 1. 三态路由

| 模式 | `mode` | 适用场景 | 特色交互与校验重点 |
| --- | --- | --- | --- |
| **Mode A** | `approval` | PR 勾选批准、门禁授权开关与判据签字回执 | SVG 堆叠拓扑（可点击+键盘激活）、PR 批量栏、门禁开关（`authorized` 优先、`default_enabled` 回退）、Tab 1/2 跨 Tab 同步回执、Tab 3 预备 Prompt |
| **Mode B** | `handoff` | 合入落盘汇报、冲突解决说明与跨机启动指令 | 冲突高亮横幅、状态 Pills（含 `blocked`+`deferred`）+ 关键字搜索、门禁落盘审计、Tab 3 动态下一环 Prompt |
| **Mode C** | `briefing` | 分层架构蓝图、能力/业务资产盘点与阶段路线图 | Tab 1 交互式分层架构 SVG + 3 要素差距卡（`现状`/`目标设计`/`核心卡点 / 债务`）、Tab 2 类别筛选 + 搜索、Tab 3 平台能力矩阵 + 路线图 + 可复制执行摘要 |

> 严禁混用模式；凡存在待人类批准/授权事项，必须路由 Mode A。

## 2. 通用必填顶层字段（3 态共用）

- `mode`: `"approval" | "handoff" | "briefing"`
- `meta`: `project_name`、`main_head_sha`、`main_head_url`（合法 `http(s)://`）、可选 `main_head_short`、`report_title`、`report_subtitle`、`generated_at`
- `steps`: 长度必须为 `3`，每项含 `actor`、`status`（`done|active|pending`）、`status_label`、`title`、`description`、`dependency`
- `kpis`: 长度必须为 `4`，每项含 `label`、`value`、`subtext`，可选 `tone`（`default|accent|success|warning|danger`）、`mono`、`url`
- `prompt`: `target_machine`、`default_mode`、`preamble`、`modes[]`（`id` 字符串比较）、`modules[]`，以及**可选** `zero_artifact_constraint`。省略或留空时，不显示强制约束红条，也不在生成的 Prompt 中追加回传约束段落；常见用法仅为简单提醒工作机不要发图片/截图，仅当调用方显式提供非空文本时才原样展示并附入 Prompt。

## 3. 模式专属字段

### Mode A（`approval`）& Mode B（`handoff`）
- `prs[]`：`id`、`number`、`title`、`url`、`head_branch`、`base_branch`、`status`（Mode A：`ready|approved|warning|blocked`；Mode B：`merged|conflict_resolved|blocked|deferred`）、`status_label`、`ci_status`、`summary`；Mode A 另含 `default_checked`、`depends_on[]`；Mode B 另含 `merge_commit_sha`、`merge_commit_url`、`conflict_note`；可选 `behavior_changes[]`（默认常显、禁止折叠，每项须含非空 `capability`、`before`、`after`、`impact`、`recovery`，可选 `source` 与 `objection_status`）
- `conflicts`（Mode B 必填）：`has_conflicts`、`summary`、`items[]`
- `gates[]`（可选）：`id`、`title`、`description`、`url`、`authorized`（布尔；兼容 `default_enabled`）
- `criteria[]`：`id`、`code`、`title`、`url`、`link_label`、`default_checked`、`status`、`status_label`；强制 3 个非 `null` 且长度 >= 4 的字符串字段 `target_and_status`、`ruling`、`unlock_and_blockers`

### Mode C（`briefing`）
- `architecture`：`layers[]`（`id`、`name`、`status` `ready|partial|gap`、`gap_id`、`summary`）、`horizontals[]`（`id`、`name`、`detail`）
- `gaps[]`：`id`、`code`、`title`、`severity`（`ok|medium|high`）、`status_label`；强制 3 个非空字符串字段 `current_state`、`target_design`、`blocker`
- `filter_options[]`：`[{"id": "all", "label": "全部"}, ...]`
- `inventory[]`：`id`、`title`、`kind`、`kind_label`、`maturity`、`tone`、`summary`、`details`（支持纯文本或白名单富文本 HTML，如 `table`/`thead`/`tbody`/`tfoot`/`caption`/`tr`/`th`/`td`/`p`/`ul`/`ol`/`li`/`code`/`pre`/`h4`/`h5`/`details`/`summary`/`b`/`strong`/`i`/`em`/`span`/`div`/`br`/`hr`；属性仅允许 `class`/`colspan`/`rowspan`/`scope`/`open`，禁止脚本、事件处理器与外链资源；可选 `details_format` 为 `"html"` 或 `"plain"`，设为 `"plain"` 时强制按纯文本转义）
- `platform_capabilities[]`：`title`、`status`、`tone`、`current`、`gap`
- `roadmap[]`：`phase`、`title`、`detail`

## 4. 跨机治理解约与图片/diff 边界

- **身份与 preflight**：配套 `execute-github-issue-pr-workflow` 时在文案/Prompt 明确 `执行者`（如 `氖基米 (neon)`）、`goal-prompt preflight` 状态与完整 `main HEAD` SHA。
- **图片与 diff 边界**：不在 HTML 报告中内嵌图片/截图或复制 raw diff hunk；GitHub 变更一律使用 Commit / PR 永久链接；跨机交接只需简单提醒工作机不要发图片即可，无额外脱敏要求。
- **确定性命令行**：
  ```bash
  python <skill-root>/scripts/render_report.py --mode <approval|handoff|briefing> --input <data.json> --output <report.html>
  python <skill-root>/scripts/validate_report.py <report.html> --mode <approval|handoff|briefing> [--strict-concise]
  ```

- **通俗决策表达与 MECE 简明预算**：所有首屏与决策正文（`meta.report_subtitle`、`steps`、`kpis`、`conflicts`、`prs[].summary`、`criteria`、`gaps`）须直接面向人类决策者，严禁跨区复读相同长句或夹杂代码块、原始评论锚点（`#issuecomment-*`）与连续 CLI 参数串（可执行命令仅放 Tab 3 `prompt`）。`validate_report.py` 会自动对超长决策字段（`subtitle > 100`、`steps.description > 85`、`kpis.subtext > 55`、`prs.summary > 110`、无冲突 `conflicts.summary > 110`、`criteria`/`gaps` 单维度 `> 120`）、跨区复读与首屏技术噪声给出告警；传入 `--strict-concise` 时将其视为阻断错误。
