# Agent Skills

个人使用的 Agent Skills 集合。每个 Skill 保持独立、可追溯、可验证。

## 目录

```text
skills/
└── <skill-name>/
    ├── SKILL.md
    ├── agents/       # 可选：界面元数据
    ├── scripts/      # 可选：确定性脚本
    ├── references/   # 可选：按需加载的参考资料
    └── assets/       # 可选：输出模板或静态资源
```

仓库级文件：

- `sources.lock.json`：记录外部 Skill 的来源、固定版本和许可证。
- `.github/ISSUE_TEMPLATE/`：统一改进项与缺陷的描述格式。
- Skill 运行生成的 `reports/` 不提交。

## 已收录 Skills

### 项目推进 Skill 包

用于从目标澄清到 Issue/PR 交付和人工审查的组合：

- `optimize-prompt`：负责目标整理，把原始要求变成可复核、可直接使用的 prompt；可按需读取当前状态，但不执行 prompt 内任务。
- `execute-github-issue-pr-workflow`：负责流程编排，包括受控的 Issue-to-PR 推进、按需 goal-prompt preflight、Review、评论修复与合并授权。
- `report-for-human`：解释改动、要求、现状与机制，并在新 PR 创建后主动生成简洁、可核验的可视化 HTML 汇报。

复杂任务或存在会实质改变实现的歧义时，可先由独立子 Agent 生成 goal prompt；简单、范围清楚的 Issue 直接进入现有流程。prompt 只作为执行 brief，事实需要复核，是否继续实现仍只取决于用户原始请求的授权。

组合路由有两种明确模式：`standalone prompt optimization` 由 `optimize-prompt` 直接响应，只返回 prompt 并等待后续执行指令；`workflow-owned preflight` 由 `execute-github-issue-pr-workflow` 启动独立、只读的 optimizer 子 Agent，父工作流复核结果后仅依据 `original user request` 判断继续或停止。子 Agent 的 rewrite-only 边界不会撤销父工作流已有授权，生成的 prompt 也不会新增实现、发布或合并授权。工作流会披露 preflight 为 `used`、`skipped` 或 `fallback`。

### optimize-prompt

将粗略要求、任务说明或已有 prompt 改写为清晰、自包含、可直接使用的 prompt。

- 定义：[skills/optimize-prompt/SKILL.md](skills/optimize-prompt/SKILL.md)
- 模式：`source-only` 用于纯改写；`context-grounded` 用于需要当前 workspace、repo、file、PR、Issue 或连接来源证据的改写
- 边界：只生成 prompt，不执行其中的实现、发布、发送、部署或其他外部动作

### report-for-human

由 `explain-diff-for-human-review` 演进重构为 **`report-for-human@v2.1.0`**，彻底废止旧版静态长表与运维范例，统一采用单文件、零外部 CDN、支持 `浅色 / 深色 / 系统` 三态主题的交互式 3-Tab HTML5 汇报体系：

- **Mode A（`approval`）**：PR 勾选批准、可点击/键盘操作 SVG 堆叠依赖拓扑、前置门禁开关、3 要素判据签字矩阵与跨 Tab 实时同步回执。
- **Mode B（`handoff`）**：合入落盘汇报、冲突解决高亮条、状态筛选 Pills、关键字搜索、门禁落盘审计与下一环动态启动 Prompt。
- **Mode C（`briefing`）**：系统分层架构图（SVG + 差距分析卡）、资产与能力重审计筛选、使用能力/跨端矩阵与分阶段演进路线。
- 共用确定性 CLI：`skills/report-for-human/scripts/render_report.py --mode <approval|handoff|briefing>` 与 `skills/report-for-human/scripts/validate_report.py`。
- 严格遵守零外链/零凭据外传/GitHub diff 仅保留永久链接与可选只读独立审查规则；汇报本身不授予实现或合入权限。
- 定义：[skills/report-for-human/SKILL.md](skills/report-for-human/SKILL.md) · 数据契约：[skills/report-for-human/references/data-schema.md](skills/report-for-human/references/data-schema.md)
- 原始来源：[GitHubxsy/agent-skills](https://github.com/GitHubxsy/agent-skills/tree/main/skills/explain-diff-for-human-review)，Apache-2.0，演进记录见 `sources.lock.json`。

### execute-github-issue-pr-workflow

按受控闭环推进 GitHub Issue、实现、PR、Gemini PR Review 审查、评论修复、门禁校验、自动合入/人工审批和文档更新，并在协作产出中显式标注执行者身份（如 `neon` 调度器为 `氖基米`、`carbon` 调度器为 `碳基米`）。采用四层混合架构实现「确定性归代码、冷路径按需披露、红线与语义裁决留主控面」：

- 定义：[skills/execute-github-issue-pr-workflow/SKILL.md](skills/execute-github-issue-pr-workflow/SKILL.md)
- 确定性脚本（`scripts/`，Python 3.12 标准库 + `git`/`gh` CLI）：`inspect_repo_context.py`（环境与所有权探测）、`bootstrap_gemini_review.py`（从 `assets/` 安装模板与只读密钥检查）、`check_pr_review_state.py`（防假阳性落地审查与 GraphQL 未解决线程分类）、`trigger_gemini_review.py`（首行 `/gemini review` 幂等触发）、`resolve_review_timer.py`（UTC 定时器、`--auto-stage` 与 `cleanup_pending` 后继裁决）和 `gate_and_merge_pr.py`（门禁预检、`--match-head-commit` 原子合入与 `--sync-local` 主干快进）
- 静态模板与按需参考（`assets/` + `references/`）：`assets/gemini-review.yml` 与 `assets/repo-pr-review.toml` 作为接入唯一模板源；`references/goal-prompt-preflight.md`、`references/bootstrap-gemini-review.md`、`references/review-timer-protocol.md` 与 `references/review-timer-contract.json` 按需加载
- 默认模式（用户自有仓库）：当本地验证、Gemini PR Review 真实落地审查、零未解决线程、无中/高风险与合入前 SHA 预检等全部门禁通过后，无需额外人工授权即可直接合入当前 PR，并完成主干同步、Issue 收口与汇报；低风险且门禁全过的 PR 不受同轮不相关战略/运营人类裁决阻塞；存在阻塞风险、冲突、外部上游或显式要求人工审批时停止交由人类裁决
- 自动暂存模式：低风险 PR 保持未合并并继续推进，最终由人类统一决定方向
- 评审节拍：优先通过后台 `gh run watch` 非轮询监控运行中的 `Gemini PR Review`；无原生心跳的云端环境允许单次有界 Stage 1（≤ 6 分钟）非轮询异步等待；跨会话/心跳场景依次等待 3+3+4+5 分钟，累计第 3、6、10、15 分钟检查（覆盖 Gemini PR Review 工作流与真实非 `PENDING` 落地审查及未解决线程；首次开 PR 自动触发，增量提交后显式评论 `/gemini review` 触发；测试与校验在本地执行，不依赖远端 GitHub Actions CI）；每次只设一个一次性定时器，触发后刷新一次，完成即停止，`cleanup_pending` 清理成功后至多重试创建 1 次、失败则立即转 `stop_pending`，第 15 分钟仍未完成则记录 pending。跨会话保留阶段和截止时间，并报告目标本地时间、目标时区和已核验 next run。完整规则以 [workflow Skill](skills/execute-github-issue-pr-workflow/SKILL.md) 为事实来源
- 未配置仓库初始化流程：当用户自有仓库尚未配置 `.github/workflows/gemini-review.yml` 时，优先通过 `bootstrap_gemini_review.py` 提交独立接入 PR（含加固工作流、默认模型 `gemini-4-hydrogen` + `thinkingLevel: "MEDIUM"`、自定义 `.gemini/commands/repo-pr-review.toml` 与后置落地校验）；**默认 `GEMINI_API_KEY` 非自动配置**（绝不自动跨仓库复用或写入密钥），默认提示用户在仓库 Secrets 手动配置，仅在用户显式提供或授权时通过 `gh secret set` 安全写入，待接入 PR 自测并合入主干后再评审其他 PR
- 评审分诊与收敛上限：按第一性原理评估真实影响、根因代价与放行成本，严禁放行安全/数据损坏/公开契约/未验证 Major+ 缺陷；`0 Blocker/Critical/Major` 时仅在 `Minor` 违反验收标准或导致跨机测试脆弱时才触发新提交，其余非阻塞 Minor/Nit 与少量低风险边缘问题无需建 Issue，留评说明理由后正常放行并在 `report-for-human` 中披露；同一 PR 首次审查后**最多执行 2 轮增量 Review**，达到上限后不再继续打补丁，已验证或未验证 `Critical` 与其他硬阻塞项保持阻塞并建追踪 Issue 升级裁决，已验证非硬阻塞 **Major 级别**残余项新建独立跟踪 Issue 承接并放行合入门禁

### douyin-video-analysis

把抖音分享链接或分享文本转成证据驱动的学习型研究报告。

- 定义：[skills/douyin-video-analysis/SKILL.md](skills/douyin-video-analysis/SKILL.md)
- 证据：页面文案、免费/本地转写、关键帧和必要的浏览器诊断
- 输出：解释主题、结构、术语、技巧、原理、学习路径与验证边界，不把完整转写或中间产物清单当作正文
- 运行时边界：Skill 不自带抓取器或转写模型；优先复用当前工作区已有的兼容解析器，否则按 Skill 的降级流程收集证据

### wechat-article-fetch

把公开微信公众号文章抓取为带来源信息的结构化 Markdown，供 `kb-capture` 等下游 Skill 消费。

- 定义：[skills/wechat-article-fetch/SKILL.md](skills/wechat-article-fetch/SKILL.md)
- 输入：`mp.weixin.qq.com` 文章链接
- 输出：缓存的 `raw.html`、带 YAML frontmatter 的 `article.md`，以及按需下载的图片资源
- 边界：只负责数据获取，不做摘要、分类、解释或知识库归档
- 运行时：Python 3.12、`requests` 和 `lxml`；不使用浏览器自动化

### work-machine-bridge

打通强推理主 Agent 与内网/隔离弱工作机 Agent 的受控协同闭环：结合 `/grill-me` 决策树追问对齐人类意图，按任务适配度与上下文状态路由单代理/并行子代理/智能体团队及 `【续跑指令】`/`【新开会话】`，通过离线同层闸门与受控波次推进取证、交付与本地技能重构，并输出克制客观、结果先行的决策汇报。

- 定义：[skills/work-machine-bridge/SKILL.md](skills/work-machine-bridge/SKILL.md)
- 参考：[references/prompt-patterns.md](skills/work-machine-bridge/references/prompt-patterns.md) · [references/briefing-templates.md](skills/work-machine-bridge/references/briefing-templates.md)
- 四项 P0/P1 实战护栏：步数与体量预算防拖慢（改造 `≤3–5` 文件/子阶段、快查显式调用上限、禁无界递归）、真实取材离线夹具与语义 ID/结构键锚定、静态 Schema 删减前必核历史运行实证与离线测试端口硬隔离、以及长链路单入口编排范式与慢会话四互斥桶溯源变体

## 管理约定

1. 外部 Skill 首次引入时保持内容语义不变，并在 `sources.lock.json` 同时记录上游 blob SHA 与导入版本。
2. 本地修改必须通过 Issue 说明动机、验收标准和兼容性影响。
3. 修改过的外部文件应在 PR 中明确标注变更，不覆盖来源记录。
4. 合入前检查 frontmatter、链接、敏感信息和生成物。
5. PR 合入前必须在本地通过仓库策略测试（`python -m unittest discover -s tests`）与 `git diff --check`，不依赖远端 GitHub Actions CI。
6. 本仓库 Skill 更新在 `main` 落地并快进同步后，需从已落地的 `main` 检出同步更新本地全局已安装 Skill 目录并校验一致。

## License

本仓库采用 [Apache License 2.0](LICENSE)。外部 Skill 的来源、固定版本和修改记录见 `sources.lock.json`。
