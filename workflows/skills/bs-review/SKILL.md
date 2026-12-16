---
name: bs-review
description: "Fresh-context, probe-verified AI code review for local diffs, branches, or PRs."
---

# Fresh-Context AI Code Review (bs-review)

Invoking `/bs-review` audits a diff using `/bs-probe` (`{{BS_PROBE_SKILL}}`) and `{{BS_ROLE_REVIEWER}}` (**Review Rubric** (role-reviewer)).
- In **T3 Code (`delegate_task`)** (standalone or Pass 1 of `/bs-run loop`): dispatches a fresh-context reviewer. Standalone without `delegate_task`: runs `{{BS_ROLE_REVIEWER}}` inline in this fresh session.
- Core conventions: `{{BS_CONVENTIONS_CORE}}`; orchestrator **Dispatch**: `{{BS_DISPATCH}}`.

> [!IMPORTANT]
> **Role Distinction:**
> - **Top-level caller**:
>   - **With `delegate_task` (or called by `/bs-run loop`)**: **NO SELF-REVIEW** (never review inline; dispatch `Code Reviewer` via `delegate_task` per **Dispatch** (dispatch); stay on `HOST_PROVIDER` unless user passed `--reviewer`/`--pairing`/`--reviewer-model`; unreachable → `PENDING_REVIEW`).
>   - **Standalone without `delegate_task`**: run Step 1, follow `{{BS_ROLE_REVIEWER}}` inline, then run Step 3 cleanup and tree-state check.
> - **Inside dispatched `Code Reviewer` thread**: do NOT dispatch; follow `{{BS_ROLE_REVIEWER}}` on `<DIFF_TARGET>` and `<BASE>` in `<REVIEW_WORKDIR>`.

## Workflow

Driven by the `review` flow (`flows/review/workflow.json`) via `"{{BS_CLI}}" next --workflow review` (using `"{{BS_CLI}}" tree hash`, `"{{BS_CLI}}" diff target [<target>]`, and `"{{BS_CLI}}" diff cleanup`):

1. **Setup**: resolve `$TARGET_REPO` and read `AGENTS.md` (**Target** (conventions-core)). Record `"{{BS_CLI}}" tree hash`.
2. **Drive `review` State**: run `"{{BS_CLI}}" next --workflow review --host "$HOST_PROVIDER" --reachable "$REACHABLE"` (add `--fact standalone=true` when invoked standalone, `--target "<t>"` if given, plus `--host-model`, `--pairing`, `--reviewer`, `--reviewer-model`, `--plan`), obey every emitted `RULE`, and execute `ACTION`:
   - `run_inline` → read `{{BS_ROLE_REVIEWER}}` and run it inline with `/bs-probe` (`{{BS_PROBE_SKILL}}`) on `<DIFF>` and `<BASE>` in `<WORKDIR>` (`UNTRACKED` in full; `PLAN_FILE: none` unless passed).
   - `dispatch` → route per **Dispatch** (dispatch), run `NEXT_CMD` (`"{{BS_CLI}}" prompt reviewer ...`), and dispatch via `delegate_task`.
3. **Cleanup, Echo & Return**:
   - `PR` emitted → run `"{{BS_CLI}}" diff cleanup <WORKDIR> <PR>`.
   - Rerun `"{{BS_CLI}}" tree hash` and compare with Step 1 (dispatched reviews also verify via **Verify** (dispatch)); apply the `review` `RULE` lines for mismatch handling, missing-section retry, and standalone vs orchestrated output.
