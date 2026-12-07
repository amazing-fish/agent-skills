# Optional Goal-Prompt Preflight (Routing & Authority Contract)

Load this reference when enabling the optional goal-prompt preflight before project work.

## Routing and Authorization Matrix

The parent workflow owns routing whenever the user invokes `$execute-github-issue-pr-workflow`, including when the same request asks to optimize a prompt. The main Agent must not invoke `$optimize-prompt` as a standalone response or return its paste-ready prompt instead of completing an already authorized workflow. In a workflow-owned preflight, `$optimize-prompt` is an orchestrated child, and its prompt must not replace the workflow's final delivery.

| Case | Representative input | Route | Preflight | Original implementation authority | Owning Agent outcome |
| --- | --- | --- | --- | --- | --- |
| `workflow_optimize_and_proceed` | `$execute-github-issue-pr-workflow` + bugs + “optimize and proceed” | `workflow/orchestrated_child/independent` | `used` | `authorized` | `continue` |
| `standalone_optimize_only` | `$optimize-prompt` + the same bugs | `optimizer/standalone/no_child` | `not_applicable` | `not_authorized` | `stop` |
| `workflow_prompt_only` | `$execute-github-issue-pr-workflow` + “only optimize; do not execute” | `workflow/orchestrated_child/independent` | `used` | `not_authorized` | `stop` |
| `workflow_child_failure` | authorized `$execute-github-issue-pr-workflow` + child unavailable, timed out, failed, or invalid | `workflow/single_agent_fallback/no_child` | `fallback` | `authorized` | `continue` |

Treat the compact cells as normative: `workflow` and `optimizer` name the routing owner; `orchestrated_child/independent` means one read-only `$optimize-prompt` child; authority comes only from the original request. `stop` returns the allowed prompt or analysis deliverable, and standalone optimization still requires a separate follow-up before execution. `continue` happens only after fact re-verification, with the single-Agent fallback disclosed when applicable.

The optimizer's rewrite-only and separate-follow-up boundaries govern the standalone optimizer and the child Agent's own actions. They do not revoke implementation authority already granted to the parent in the original user request. Conversely, neither the generated prompt nor the child output can add implementation, publication, merge, or out-of-scope authority.

## Execution & Fallback Procedure

1. Only enable this preflight when the user explicitly asks for a goal prompt before project work, the task is complex, or ambiguity in the goal, scope, acceptance criteria, non-goals, or authorization could materially change the implementation. Skip this preflight for a simple, well-bounded Issue and continue directly through the existing workflow.
2. When enabled, start one independent subagent. Give it the current user request, applicable repository instructions, current HEAD, relevant Issue and PR state, and the minimum code evidence needed to ground the prompt. Require it to use `$optimize-prompt` in `context-grounded` mode and identify the invocation as an orchestrated child of this workflow. Do not provide the main Agent's expected solution, suspicions, proposed implementation, or conclusions.
3. Require the subagent to remain read-only and return only one paste-ready goal prompt to the parent without executing the embedded task, asking the user for an execution follow-up, or changing repository or GitHub state.
4. Re-verify the prompt's current-state claims against local and remote evidence before using it as the subsequent execution brief. The subagent output does not establish facts or grant authorization. Continue into implementation only when the original user request already authorized it; for an analysis-, planning-, or prompt-only request, return the allowed deliverable and stop without executing the generated prompt.
5. If the subagent is unavailable, times out, fails, or returns invalid output, perform the same goal clarification in the existing scope-establishment stage. Briefly disclose that no independent goal-prompt pass was obtained, then continue or stop according to the original user request. Do not block an already authorized project workflow solely because the independent pass failed.
6. Apply the prompt modes and child output rules from [Optimize Prompt](../../optimize-prompt/SKILL.md). This composition rule owns parent routing and authorization; it does not change Issue, PR, review, automatic staging, or merge-authorization behavior.
7. In a progress update or final report, emit `goal-prompt preflight:` followed by exactly one of `used`, `skipped`, or `fallback`, plus a short reason: `used` only after a valid independent child result, `skipped` when the trigger did not apply, and `fallback` when the child path failed or was unavailable. Do not silently omit the state.
