---
name: execute-github-issue-pr-workflow
description: Execute a lightweight governed GitHub Issue-to-PR delivery loop with an optional independent goal-prompt preflight, executor identity tracking, focused implementation, clickable commit and PR links, Gemini PR Review monitoring (background gh run watch or staged 3+3+4+5-minute waits with landed-review verification), first-principles finding triage, visual human reports, controlled merge or staging, Issue reconciliation, and documentation updates. Use when repeatedly advancing repository Issues, shepherding PRs, handling Gemini PR Review and local verification feedback, or following the user's established GitHub workflow.
---
# Execute GitHub Issue–PR Workflow

Treat GitHub remote state as authoritative. Preserve unrelated work and never commit directly to the default branch.

## Establish scope and mode

1. Inspect repository instructions, ownership, default branch, working tree, relevant Issues/PRs, checks, and docs.
2. For a user-owned repository (verified via `gh repo view` / `gh auth status` that the repository owner matches the user's account), create a ready-for-review PR without extra approval. For external upstreams, work only in the user's fork and obtain approval before creating an upstream Issue, opening a Draft upstream PR, or otherwise contacting maintainers.
3. **Executor identity (`执行者`):** When multiple schedulers or agents share one repository account, always state `执行者: <name>` in PR descriptions, Issue/PR comments, progress updates, and human reports:
   - Antigravity `neon` scheduler → `氖基米` (`氖基米 (neon)`)
   - Antigravity `carbon` scheduler → `碳基米` (`碳基米 (carbon)`)
   - Other runtimes/agents → use their explicit runtime/machine/agent label (never guess an unverified scheduler).
4. Reuse an existing Issue when it covers the work; otherwise create one before non-trivial implementation where authorized. Keep scope and acceptance criteria bounded.
5. Use neutral links such as `Refs #N` unless automatic Issue closure is explicitly authorized.
6. Use default direct-merge mode for user-owned repositories unless the user explicitly requests manual merge approval or enables automatic staging mode:
   - **Default (direct merge after gates pass):** in a user-owned repository, once all merge gates pass (local verification, completed Gemini PR Review on the current HEAD with landed review evidence and zero unresolved threads, no blocking risk or conflict, and visual report generated), merge the PR directly without waiting for an extra human merge-approval turn, then reconcile the Issue and proceed. Stop for human decision whenever a hard-blocking residual, medium-or-higher risk, conflict, unresolved decision, or external-upstream boundary applies.
   - **Manual approval (when explicitly requested):** stop after review and diff evidence; merging requires a later explicit approval naming the current PR, base SHA, and exact HEAD SHA.
   - **Automatic staging:** a reviewed low-risk PR stays open and unmerged while the next Issue starts. Branch independent follow-ups from the current default branch; stack only genuine dependencies and record their order. Stop for human direction when risk appears, PRs conflict, the vision is complete, or the actionable queue is empty.

## Run the optional goal-prompt preflight

The parent workflow owns routing whenever the user invokes this workflow, including when the same request asks to optimize a prompt. The main Agent must not invoke `$optimize-prompt` as a standalone response or return its paste-ready prompt instead of completing an already authorized workflow. In a workflow-owned preflight, `$optimize-prompt` is an orchestrated child, and its prompt must not replace the workflow's final delivery.

Use these combination cases as the authorization and routing contract:

| Case | Representative input | Route | Preflight | Original implementation authority | Owning Agent outcome |
| --- | --- | --- | --- | --- | --- |
| `workflow_optimize_and_proceed` | `$execute-github-issue-pr-workflow` + bugs + “optimize and proceed” | `workflow/orchestrated_child/independent` | `used` | `authorized` | `continue` |
| `standalone_optimize_only` | `$optimize-prompt` + the same bugs | `optimizer/standalone/no_child` | `not_applicable` | `not_authorized` | `stop` |
| `workflow_prompt_only` | `$execute-github-issue-pr-workflow` + “only optimize; do not execute” | `workflow/orchestrated_child/independent` | `used` | `not_authorized` | `stop` |
| `workflow_child_failure` | authorized `$execute-github-issue-pr-workflow` + child unavailable, timed out, failed, or invalid | `workflow/single_agent_fallback/no_child` | `fallback` | `authorized` | `continue` |

Treat the compact cells as normative: `workflow` and `optimizer` name the routing owner; `orchestrated_child/independent` means one read-only `$optimize-prompt` child; authority comes only from the original request. `stop` returns the allowed prompt or analysis deliverable, and standalone optimization still requires a separate follow-up before execution. `continue` happens only after fact re-verification, with the single-Agent fallback disclosed when applicable.

The optimizer's rewrite-only and separate-follow-up boundaries govern the standalone optimizer and the child Agent's own actions. They do not revoke implementation authority already granted to the parent in the original user request. Conversely, neither the generated prompt nor the child output can add implementation, publication, merge, or out-of-scope authority.

1. Only enable this preflight when the user explicitly asks for a goal prompt before project work, the task is complex, or ambiguity in the goal, scope, acceptance criteria, non-goals, or authorization could materially change the implementation. Skip this preflight for a simple, well-bounded Issue and continue directly through the existing workflow.
2. When enabled, start one independent subagent. Give it the current user request, applicable repository instructions, current HEAD, relevant Issue and PR state, and the minimum code evidence needed to ground the prompt. Require it to use `$optimize-prompt` in `context-grounded` mode and identify the invocation as an orchestrated child of this workflow. Do not provide the main Agent's expected solution, suspicions, proposed implementation, or conclusions.
3. Require the subagent to remain read-only and return only one paste-ready goal prompt to the parent without executing the embedded task, asking the user for an execution follow-up, or changing repository or GitHub state.
4. Re-verify the prompt's current-state claims against local and remote evidence before using it as the subsequent execution brief. The subagent output does not establish facts or grant authorization. Continue into implementation only when the original user request already authorized it; for an analysis-, planning-, or prompt-only request, return the allowed deliverable and stop without executing the generated prompt.
5. If the subagent is unavailable, times out, fails, or returns invalid output, perform the same goal clarification in the existing scope-establishment stage. Briefly disclose that no independent goal-prompt pass was obtained, then continue or stop according to the original user request. Do not block an already authorized project workflow solely because the independent pass failed.
6. Apply the prompt modes and child output rules from [Optimize Prompt](../optimize-prompt/SKILL.md). This composition rule owns parent routing and authorization; it does not change the existing Issue, PR, review, automatic staging, or merge-authorization behavior below.
7. In a progress update or final report, emit `goal-prompt preflight:` followed by exactly one of `used`, `skipped`, or `fallback`, plus a short reason: `used` only after a valid independent child result, `skipped` when the trigger did not apply, and `fallback` when the child path failed or was unavailable. Do not silently omit the state.

## Implement and publish

1. Branch from the current base and implement only the Issue acceptance criteria.
2. Add focused tests and update affected docs. Run the relevant tests, lint, and type/diff checks locally (this workflow does not rely on or require remote GitHub Actions CI for test/lint verification; only the dedicated **Gemini PR Review** workflow is tracked for AI code review); record exact commands, results, and any unavailable checks.
3. Commit and push focused changes. Immediately return a full clickable URL for every pushed commit: `https://github.com/<owner>/<repo>/commit/<sha>`.
4. Open or update a concise PR with the linked Issue, purpose, changes, exclusions, risks, validation, and screenshots when useful.
5. Immediately return the full clickable PR URL after creation or material update.

After creating each new PR, use the installed `report-for-human` skill to immediately deliver a concise visual HTML report. Show current changes, evidence and limitations even while review is pending; refresh the same report after material state changes. This report does not expand implementation or merge authority.

## Check AI Review efficiently

Repositories use **Gemini PR Review** (via `.github/workflows/gemini-review.yml` powered by `google-github-actions/run-gemini-cli` and `GEMINI_API_KEY`) as the sole AI code reviewer alongside local verification (tests, lint, type/diff checks executed locally; this workflow does not rely on or require remote GitHub Actions CI for tests). Ignore any legacy third-party review apps that may still emit skipped or rate-limited notices. Track **Gemini PR Review** workflow runs, landed GitHub PR reviews, inline comments, and unresolved threads across the review wait cadence.

### Bootstrap Gemini PR Review for unconfigured repositories

When working in a user-owned repository that has not yet configured `.github/workflows/gemini-review.yml`:

1. **Detect missing setup early:** during scope establishment (or before expecting AI review), inspect `.github/workflows/gemini-review.yml` (and check `gh secret list` where permitted to see whether `GEMINI_API_KEY` is already configured).
2. **Scaffold a dedicated setup PR:** when `.github/workflows/gemini-review.yml` is absent and the user authorizes onboarding (or asks to run this workflow on an unconfigured user-owned repo), open a dedicated setup PR adding:
   - a hardened `.github/workflows/gemini-review.yml` (pinned 40-char Action SHAs for `actions/checkout` and `google-github-actions/run-gemini-cli`, `persist-credentials: false`, job-level `concurrency`, default model `gemini-4-hydrogen` with `modelConfigs.customAliases["gemini-4-hydrogen"]` setting `thinkingConfig.thinkingLevel: "MEDIUM"` while omitting legacy sampling parameters, `tools.core: ["mcp_github_*"]` with `github-mcp-server` scoped to `pull_request_read` / `pull_request_review_write` / `add_comment_to_pending_review`, `pull_request` `opened`/`ready_for_review` + `issue_comment` `/gemini review` or `@gemini-cli /review` + `workflow_dispatch`, graceful skip when `GEMINI_API_KEY` is missing on automatic PR open, and a post-run `Verify review landed on PR` check); and
   - a repository-owned custom review prompt `.gemini/commands/repo-pr-review.toml` reading `@{.gemini/context.json}` so upstream action updates cannot overwrite the prompt.
3. **Manual `GEMINI_API_KEY` by default (never auto-provision or copy keys):** do **not** automatically generate, reuse, copy across repositories, or commit `GEMINI_API_KEY` by default. If `GEMINI_API_KEY` is not yet configured in `Repository Settings → Secrets and variables → Actions`, stop and instruct the user to add it manually (optionally overriding `GEMINI_MODEL`, which defaults to `gemini-4-hydrogen` at `MEDIUM` thinking level). Only run `gh secret set GEMINI_API_KEY` via stdin when the user explicitly provides a key or explicitly authorizes writing it for that specific repository—never print, log, or commit any secret value, and remind the user to rotate keys pasted in chat if appropriate.
4. **Verify and merge setup first:** once `GEMINI_API_KEY` is present, let the setup PR self-test `Gemini PR Review` (verifying a real non-`PENDING` review lands), merge the setup PR into the default branch so `issue_comment` triggers become active, and then trigger `/gemini review` on any pre-existing open PRs.

### Trigger and verify Gemini PR Review

1. **Automatic vs. manual triggers:**
   - Opening a non-draft, non-fork PR (or marking a draft PR ready for review) triggers `Gemini PR Review` automatically via `pull_request` (`opened` / `ready_for_review`).
   - **Incremental pushes (new HEAD on an existing PR):** `.github/workflows/gemini-review.yml` intentionally omits `synchronize` to avoid burning API quota on WIP pushes. After pushing a fix commit in an incremental review round, explicitly trigger **one** re-review on the new HEAD by posting a PR comment starting on line 1 with `/gemini review` (or `@gemini-cli /review <focus>`), or via `gh workflow run gemini-review.yml -f pr_number=<N>`. Note that `issue_comment` triggers always execute the workflow definition on the default branch (`main`).
2. **Verify landed review evidence (anti-false-positive rule):**
   - Inspect BOTH the workflow run (`gh run list --workflow "Gemini PR Review"`) AND actual PR reviews (`gh api repos/<owner>/<repo>/pulls/<N>/reviews` + `pulls/<N>/comments`).
   - **Never treat a green Actions run alone as Passed.** A completed review requires a submitted review (`state != "PENDING"`, typically `COMMENTED` by `github-actions[bot]`) whose `commit_id == <HEAD_SHA>` or `submitted_at >= <HEAD_commit_time>` (and `>= <run_started_at>`). If a workflow run exits `success` with zero landed review for the current HEAD, treat it as a **silent no-op failure** (check `tools.core` MCP allowlist `["mcp_github_*"]`, `GEMINI_API_KEY` secret, and job logs).
   - Reaction cues on comment triggers: `👀` acknowledges start; `🚀` confirms post-run landed-review verification passed.
3. **Preferred background watch in shell runtimes:** when a `Gemini PR Review` run ID for the current HEAD is already live (`queued` or `in_progress`) and the runtime supports non-blocking background commands, launch a single `gh run watch <run_id> -R <owner>/<repo> --exit-status` task instead of polling. When waiting across turns or via thread heartbeats, use the staged timer contract below.

### Schedule the review timer safely

Treat each deadline in the 3+3+4+5-minute sequence as an absolute instant, not as local wall-clock fields. Use [the review timer contract](references/review-timer-contract.json) as the normative state-machine data. It preserves the native relative schedule, verified UTC heartbeat fallback, pending stop, and fail-closed cleanup outcomes. If this Skill contains `scripts/resolve_review_timer.py`, prefer it to compute `target_at_utc`, derive the UTC RRULE fields, and verify the resolved next run. If the script is unavailable, apply the same calculations and contract directly.

1. Capture `cycle_started_at_utc` once for each new HEAD. For stage 1–4 compute `target_at_utc = cycle_started_at_utc + [3, 6, 10, 15][stage - 1] minutes`. Use `--stage` and `--cycle-start` when calling the resolver for an existing cycle; never replace the saved cycle start with the current time. Prefer an environment-native relative one-shot wait. In a thread-heartbeat runtime, use a heartbeat attached to the current thread; do not create a standalone cron automation for this follow-up.
2. If the heartbeat surface accepts only an RRULE, derive `BYHOUR`, `BYMINUTE`, `BYSECOND`, and `BYDAY` from `target_at_utc` in UTC and ensure the first future occurrence identifies the intended instant. Never copy the user's local wall-clock fields into the RRULE. Use a timezone-aware conversion only to present the target in the user's time zone.
3. Treat a rejected `DTSTART`, a relative `COUNT=1` rule with no future run, or any other native scheduling failure as a failure of that path. Do not fall back to local wall-clock fields. Try a UTC RRULE heartbeat only when its first occurrence can be verified; if that path is also rejected, report `AI review pending`.
4. After creating or updating the timer, read its resolved next run. If the surface does not expose that value, read equivalent persisted schedule evidence and independently resolve its first future occurrence. Accept it only when it is in the future and differs from `target_at_utc` by at most 60 seconds.
5. If the next run is outside tolerance or cannot be verified, delete that exact timer immediately. If deletion fails, pause it and report its identifier and cleanup failure. Do not wait on or silently retain an invalid timer.
6. When the timer fires, clean up its durable record before completing the refresh cycle. Also clean up an obsolete timer when the PR HEAD changes. Report the target local time, target time zone, and verified next run without exposing a raw RRULE unless the user asks for it.

For each new ready-for-review PR HEAD:

1. Use the wait sequence **3 minutes → 3 minutes → 4 minutes → 5 minutes** for each HEAD: check at cumulative minutes **3, 6, 10 and 15** from the cycle start (or watch the live `Gemini PR Review` run once via background `gh run watch`). Record PR URL, HEAD, cycle start, completed wait stage, next deadline, and `Gemini PR Review` run/review state. Set only the next one-shot timer under the contract above; do not poll while it is active. On a later turn, resume the saved stage and deadline rather than restarting or duplicating the sequence.
2. At each deadline (or when `gh run watch` completes), refresh once: HEAD, `Gemini PR Review` workflow run status, submitted PR reviews, conversation and inline comments, unresolved threads, and mergeability. If HEAD changed, clean up the old timer and begin the 3-minute first stage for the new HEAD. After a delayed resumption, refresh once, skip elapsed deadlines and schedule only the next future stage; do not issue catch-up polls.
3. Classify that refresh:
   - **Passed:** stop waiting. Continue only if there is verified evidence that configured AI reviewer checks (**Gemini PR Review**) actually completed a review of the current HEAD with a landed non-`PENDING` submitted review (not merely a green status check—treat silent no-ops, cancelled, skipped, or failed runs as pending or blocked), local verification (tests, lint, type/diff checks) succeeded, no actionable feedback remains, and no unresolved thread from any reviewer remains; document any explicit check waiver.
   - **In progress:** do not nag or re-trigger the reviewer while a `Gemini PR Review` run for the current HEAD is still `queued` or `in_progress`; continue watching or advance to the next wait stage if one remains.
   - **Not triggered:** trigger only an explicitly configured active AI reviewer once if needed (`/gemini review` or `@gemini-cli /review <focus>` on line 1, or `workflow_dispatch`) and return the comment or check URL. Preserve the current sequence; do not repeat an already posted trigger or reset the waits after a turn boundary.
   - **Findings or failures:** diagnose failed/cancelled/no-op runs from job logs first; triage review findings under "Resolve findings"; when a Must-fix defect or failed check requires code changes and the bounded incremental review cap permits another round, fix in scope issues on the same branch (from Gemini PR Review, human reviewers, or failed local checks), test, push, and return the new commit URL, explicitly posting `/gemini review` on the new HEAD and starting a fresh sequence only when a push creates a new HEAD. When every finding is dismissed with rationale or the 2-incremental-round cap is reached, do not push; follow the triage, follow-up Issue, and thread-resolution steps in "Resolve findings" instead.
4. After a pending classification, schedule only the next future stage under the timer contract if one remains. Never infer success from elapsed time, silence, `👀` acknowledgement, or a green workflow run without a landed review. If the final 15-minute check is still pending, stop automatic waiting for that HEAD and checkpoint the exhausted sequence; do not loop or silently restart it.
5. If waiting cannot continue earlier, preserve the current stage. Report `AI review pending`, PR URL, HEAD, reviewer state, completed stage and next refresh time, or explicitly state that the sequence is exhausted and a later refresh is needed.

## Resolve findings

Evaluate every Gemini PR Review or human reviewer finding from **first principles** before editing code—do not blindly patch every Minor/`🟢 Low`/Nit item:

1. **First-principles triage (3 checks):** assess (a) real-world impact and likelihood (data loss/corruption, security boundary, public contract breach, concurrency/crash, or measurable performance regression), (b) whether a fix cleans up the root cause or piles on defensive special-case patches/state, and (c) the actual cost of deferring or dismissing it.
   - **Must fix (within the 2-incremental-round budget):** Blocker, `🔴 Critical`, `🟠 High` / Major, or any verified security, data-integrity, public-contract, concurrency, or test-flakiness defect → fix at its root and add focused regression coverage while the incremental review budget permits. Never silently dismiss security boundaries, data corruption, public-contract violations, or unverified Major/Critical findings.
   - **Piggyback only:** tiny, zero-complexity-bloat cleanups (e.g., 1–5 lines, including minor `🟡 Medium` / `🟢 Low` improvements) → fold in only when a required fix commit is already being pushed; never start a new commit solely for nits. When no required fix commit is pending, handle them under **Dismiss with rationale** below (no standalone commit and no follow-up Issue).
   - **Dismiss with rationale:** non-blocking Minor/`🟢 Low`/low-impact `🟡 Medium`/Nit findings, low-risk extreme edge cases, spec-purism nits, or subjective style preferences → leave the code untouched, reply on the PR thread with the first-principles rationale (impact, likelihood, and why avoiding patch churn is better), resolve the thread, and explicitly disclose dismissed low-risk items in the `report-for-human` report so the human reviewer retains final discretion (do not open a follow-up Issue for non-blocking Minor/Nit items).
2. **Bounded incremental review cap (at most 2 incremental review rounds):** after the initial review, execute **at most 2 incremental review/fix rounds** on the same PR to prevent AI-to-AI patch creep. Once 2 incremental rounds have completed, do not push additional patch commits to the PR:
   - **Hard-blocking residuals:** a genuine **Blocker, security vulnerability, data-loss/corruption risk, verified public-contract violation, breaking regression, or unverified Critical/Major finding** keeps the PR blocked after 2 incremental rounds—file a dedicated tracking Issue documenting root cause and scope, keep the blocking thread unresolved and the PR marked blocked, and escalate to human decision rather than looping.
   - **Verified non-hard-blocking Major residuals:** verify first that no hard-blocking defect is hidden, then file a **new follow-up Issue** instead of endlessly patching or silently halting—link the new Issue in each residual thread, resolve those threads, explicitly disclose the deferred Major items and follow-up Issue in the `report-for-human` report, and proceed directly to the merge gate.
   - **Non-blocking Minor/Nit/Trivial residuals:** do not open a follow-up Issue; dismiss normally with a brief first-principles rationale, resolve the thread, disclose in `report-for-human`, and proceed directly to the merge gate.
3. Split risky or scope-changing work; create a follow-up Issue for Major architectural or out-of-scope findings.
4. Resolve threads only after the fix, follow-up Issue link, or first-principles rationale is verified. Re-check current comments, runs, conflicts, acceptance criteria, and docs before declaring readiness.

## Gate merge or staging

Never merge a PR before all merge gates pass for the current HEAD. A timer or auto-merge setting cannot bypass this boundary.

Require all of the following:

- acceptance criteria and local verification (tests, lint, type/diff checks) plus all relevant checks pass or have an explicit documented waiver;
- configured AI reviewer checks (**Gemini PR Review**) show a completed workflow run and verified landed submitted review (`state != "PENDING"`) for the current HEAD (treating silent no-ops, skipped, cancelled, or failed runs as blocked) with no pending or failing status;
- no blocking review decision, unresolved feedback (from Gemini PR Review or human reviewers), unresolved review thread, conflict, or scope decision remains;
- validation and docs match the current code;
- the installed `report-for-human` skill produces a report for the current diff.

In default mode for a user-owned repository, once all merge gates pass with no confirmed medium-or-higher risk or unresolved decision, merge the PR directly without waiting for an extra human merge-approval turn. When manual merge approval is explicitly requested, or when a blocking risk, conflict, or unresolved decision requires human review, present the report for the current base and HEAD and request approval naming that PR, base SHA, and HEAD SHA; any base or HEAD change invalidates the report and approval. Merge only in a later user turn. External upstream repositories always require explicit human approval before merge or maintainer contact. In automatic staging mode, stage only when the report says `建议合入` with no confirmed medium-or-higher risk or unresolved decision. Automatic staging never authorizes merging.

Immediately before merging, require base and HEAD to equal the verified and reported SHAs (and approved SHAs when manual approval applies), then recheck PR state, Gemini PR Review status, threads, and mergeability; fail the precheck if any review thread remains unresolved. On the merge operation itself, pass `--match-head-commit <HEAD_SHA>` (or the equivalent GitHub Merge API `sha` condition) so the merge fails atomically if HEAD changes after the precheck. Never bypass protection or force-push.

## Reconcile and continue

1. If merged, verify the merge commit landed, fast-forward the local default branch to that landed commit (and when this repository updates skills, sync global installed skills from that landed checkout and verify the update succeeded), refresh the `report-for-human` deliverable (Mode B `handoff` when landing), and return clickable PR and merge-commit URLs. If staged, keep the PR unmerged and record its URL, exact HEAD, and dependencies.
2. Close or update the Issue only for landed work and within the user's authorization; keep staged Issues open. Return the Issue URL and residual work.
3. Update docs when commands, contracts, schemas, defaults, operations, safety boundaries, or user-visible behavior change.
4. After every two merged feature Issues, or two staged feature Issues in automatic staging mode, refresh roadmap/status docs and reconcile related Issues. Label unmerged work as `staged` and link its PR and exact HEAD.
5. Stop instead of guessing when authorization, the report skill, review success, checks, permissions, conflicts, credentials, or a material scope decision blocks progress.
