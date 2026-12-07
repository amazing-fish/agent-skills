---
name: execute-github-issue-pr-workflow
description: Execute a governed GitHub Issue-to-PR delivery loop with deterministic scripts for context probing, Gemini PR Review verification, idempotent triggering, fail-closed merge gating, and UTC-safe review timers, alongside first-principles triage, report-for-human deliverables, and bounded reconciliation.
---
# Execute GitHub Issue–PR Workflow

Treat GitHub remote state as authoritative. Preserve unrelated work and never commit directly to the default branch.

## Core boundaries and modes

- **Ownership:** In user-owned repos (`owner == viewer`), open ready-for-review PRs and direct-merge when gates pass. In external upstreams, work only in your fork and obtain explicit human approval before upstream Issues, Draft PRs, maintainer contact, or merging.
- **Executor identity (`执行者`):** State `执行者: <name>` in PR descriptions, comments, updates, and reports: `neon` → `氖基米 (neon)`; `carbon` → `碳基米 (carbon)`; other runtimes → verified label (never guess).
- **Delivery modes (user-owned repos):**
  - **Default (direct merge):** Merge directly once all gates pass with no medium+ risk or unresolved decision. Decouple independent low-risk gate-passed PRs from unrelated strategic/operational decisions in the same turn.
  - **Manual approval (when requested, or on risk/conflict/unresolved decision):** Stop after review and `report-for-human` evidence; require later explicit SHA-bound approval.
  - **Automatic staging:** Keep reviewed low-risk PRs unmerged while advancing independent work from the default branch (stack only genuine dependencies). Never authorizes merging.
- **Secrets & stop rule:** Keep `GEMINI_API_KEY` manual by default (never auto-generate, reuse across repos, print, or commit). Stop instead of guessing when authorization, `report-for-human`, review evidence, permissions, conflicts, credentials, or scope blocks progress.

## Deterministic scripts

Prefer bundled stdlib scripts under `scripts/` (JSON stdout); if unavailable, run equivalent verified `git`/`gh` checks without relaxing any gate:

| Script | Responsibility |
| --- | --- |
| `scripts/inspect_repo_context.py` | Probe git state, ownership (`user_owned` vs `external_upstream`), open PRs, and Gemini setup/secret status |
| `scripts/bootstrap_gemini_review.py` | Install static `assets/` templates into unconfigured repos and check `GEMINI_API_KEY` read-only |
| `scripts/check_pr_review_state.py` | Verify `Gemini PR Review` runs, landed `state != "PENDING"` reviews, GraphQL unresolved threads, and round count |
| `scripts/trigger_gemini_review.py` | Idempotently post line-1 `/gemini review` (or `workflow_dispatch`) on current HEAD |
| `scripts/resolve_review_timer.py` | Compute `target_at_utc`, UTC RRULE fields, `--auto-stage`, 60s verification, and bounded cleanup successor |
| `scripts/gate_and_merge_pr.py` | Enforce fail-closed prechecks, atomic `--match-head-commit` merge, and ff-only local default sync |

## Establish scope and mode

1. Run `scripts/inspect_repo_context.py` and read repo instructions, docs, open Issues/PRs, and checks.
2. Reuse an existing Issue when applicable; otherwise open a bounded Issue where authorized. Use neutral links (`Refs #N`) unless auto-closure is authorized.
3. If `.github/workflows/gemini-review.yml` is absent in an authorized user-owned repo, follow [bootstrap-gemini-review.md](references/bootstrap-gemini-review.md) (`scripts/bootstrap_gemini_review.py` + `assets/`) to land the setup PR first.

## Optional goal-prompt preflight

Skip for simple, well-bounded Issues. Enable only when requested, complex, or goal/scope ambiguity could materially change implementation; when enabled, load [goal-prompt-preflight.md](references/goal-prompt-preflight.md).

- Parent workflow owns routing and authorization: a read-only `$optimize-prompt` child never replaces final delivery and never grants or revokes original-request authority.
- Always emit `goal-prompt preflight: used|skipped|fallback` with a short reason in updates and final reports.

## Implement and publish

1. Branch from base, implement only Issue acceptance criteria, add focused tests, and update affected docs.
2. Verify locally (tests, lint, type/diff checks — this workflow does not rely on or require remote GitHub Actions CI for tests; only **Gemini PR Review** is tracked for AI review) and record exact commands and results.
3. Commit and push focused changes; immediately return `https://github.com/<owner>/<repo>/commit/<sha>` for every pushed commit and the clickable PR URL upon creation or material update.
4. After creating each new PR, use `report-for-human` to immediately deliver a concise visual HTML report even while review is pending (refresh on material updates; deliver Mode B `handoff` once a direct-merge PR lands). Reports never grant implementation or merge authority.

## Check AI Review efficiently

**Gemini PR Review** (`.github/workflows/gemini-review.yml`, default `gemini-4-hydrogen` / `MEDIUM` thinking) is the sole AI reviewer; ignore legacy third-party review apps.

1. Non-draft PR open/ready triggers automatically; after incremental fix pushes (no `synchronize`), run `scripts/trigger_gemini_review.py --pr <N>` once for line-1 `/gemini review`.
2. Check state via `scripts/check_pr_review_state.py --pr <N>`: require a submitted review (`state != "PENDING"`) matching current HEAD or commit/run timestamps (green Actions run with zero landed review = `SILENT_NOOP`, blocked).
3. Act on classification:
   - **`PASSED`:** Stop waiting and proceed to merge gating.
   - **`IN_PROGRESS`:** Do not re-trigger; watch `active_run_id` via one background `gh run watch <run_id> -R <owner>/<repo> --exit-status`.
   - **`NOT_TRIGGERED` / `SILENT_NOOP` / `FAILED` / `SKIPPED`:** Diagnose job logs on failures/no-ops; trigger once via `scripts/trigger_gemini_review.py` only when untriggered on current HEAD.
   - **`HAS_FINDINGS` / `CHANGES_REQUESTED` / `CONFLICT`:** Triage below; push only for required fixes within the 2-incremental-round cap, starting a fresh cycle on the new HEAD.
4. When waiting asynchronously without live `gh run watch` (bounded Stage 1 wait or cross-turn thread heartbeat), load [review-timer-protocol.md](references/review-timer-protocol.md) and [the review timer contract](references/review-timer-contract.json) using `scripts/resolve_review_timer.py`.

## Resolve findings

Evaluate every Gemini PR Review or human finding from **first principles** (real-world impact/likelihood, root-cause cleanliness vs patch churn, deferral cost):

- **Must fix (within cap):** Blocker, `🔴 Critical`, `🟠 High`/Major, or verified security, data-integrity, public-contract, concurrency, or test-flakiness defect → fix at root + add focused test. In `0 Blocker/Critical/Major` runs, commit a `Minor` fix only if it violates acceptance criteria or causes cross-machine test flakiness. Never silently dismiss security boundaries, data corruption, public-contract violations, or unverified Major/Critical findings.
- **Piggyback only:** Tiny (1–5 line) zero-bloat cleanup → fold only into an already-required fix commit; never start a standalone commit for nits.
- **Dismiss with rationale:** Non-blocking `Minor`/`🟢 Low`/low-impact `🟡 Medium`/Nit → leave code untouched, reply with first-principles rationale, resolve thread, and explicitly disclose dismissed low-risk items in `report-for-human` (no follow-up Issue).

**Bounded incremental review cap (at most 2 incremental review/fix rounds):** After 2 incremental rounds complete, push no more patch commits to the PR:
- **Hard-blocking residuals** (Blocker, security vulnerability, data-loss/corruption risk, verified public-contract violation, breaking regression, **verified or unverified `Critical`**, or **unverified Major**): file a dedicated tracking Issue, keep the blocking thread unresolved and the PR marked blocked, and escalate to human decision.
- **Verified non-hard-blocking Major residuals:** verify first that no hard-blocking defect is hidden, then file a **new follow-up Issue** instead of endlessly patching or silently halting—link it in each residual thread, resolve those threads, disclose in `report-for-human`, and proceed directly to the merge gate.
- **Non-blocking Minor/Nit/Trivial residuals:** do not open a follow-up Issue; dismiss with rationale, resolve threads, disclose in `report-for-human`, and proceed directly to the merge gate.

Split risky or scope-changing work; resolve threads only after fix, follow-up Issue link, or rationale is verified.

## Gate merge or staging

Never merge a PR before all merge gates pass for the current HEAD. A timer or auto-merge setting cannot bypass this boundary.

Require all of the following:
- acceptance criteria, local verification (tests, lint, type/diff checks), and any explicit check waivers pass;
- `scripts/check_pr_review_state.py` returns `PASSED` for current HEAD (`state != "PENDING"` landed review, zero unresolved threads, no silent no-op/failed/skipped/pending run, mergeable);
- no blocking human feedback, unresolved thread, conflict, or scope decision remains, validation and docs match code, and `report-for-human` covers the current diff.

In default mode for a user-owned repository, once all merge gates pass with no confirmed medium-or-higher risk or unresolved decision, merge the PR directly without waiting for an extra human merge-approval turn. When manual merge approval is explicitly requested, or when a blocking risk, conflict, or unresolved decision requires human review, present the report for the current base and HEAD and request approval naming that PR, base SHA, and HEAD SHA; any base or HEAD change invalidates the report and approval. Merge only in a later user turn. External upstream repositories always require explicit human approval before merge or maintainer contact. In automatic staging mode, stage only when the report says `建议合入` with no confirmed medium-or-higher risk or unresolved decision. Automatic staging never authorizes merging.

Immediately before merging, run `scripts/gate_and_merge_pr.py --pr <N> --expected-base <BASE_SHA> --expected-head <HEAD_SHA> --sync-local` (or equivalent manual precheck + `gh pr merge`): require base and HEAD to equal the verified and reported SHAs (and approved SHAs when manual approval applies), fail the precheck if any review thread remains unresolved. On merge, pass `--match-head-commit <HEAD_SHA>` atomically. Never bypass protection or force-push.

## Reconcile and continue

1. If merged, verify the merge commit landed, fast-forward the local default branch (`--sync-local`), refresh `report-for-human` Mode B (`handoff`), and return clickable PR and merge-commit URLs. If staged, keep unmerged and record URL, exact HEAD, and dependencies.
2. Close or update the Issue only for landed work within authorization; keep staged Issues open. Update docs when commands, contracts, schemas, defaults, operations, or safety boundaries change.
3. After every two merged or staged feature Issues, refresh roadmap/status docs and reconcile related Issues (label unmerged work `staged` with PR URL and exact HEAD).
