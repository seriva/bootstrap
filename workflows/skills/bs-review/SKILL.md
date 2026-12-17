---
name: bs-review
description: "Fresh-context, probe-verified AI code review for local diffs, branches, or PRs."
---

# Fresh-Context AI Code Review (bs-review)

Invoking `/bs-review` audits a diff using `/bs-probe` (`{{BS_PROBE_SKILL}}`) and `{{BS_ROLE_REVIEWER}}` (**Review Rubric** (role-reviewer)).
- Core conventions: `{{BS_CONVENTIONS_CORE}}`; orchestrator **Dispatch**: `{{BS_DISPATCH}}`.
- **Inside a dispatched `Code Reviewer` thread**: never dispatch; follow `{{BS_ROLE_REVIEWER}}` on `<DIFF_TARGET>` and `<BASE>` in `<REVIEW_WORKDIR>`.
- **Otherwise** run the workflow below. Its `RULE` lines decide inline vs dispatch: **NO SELF-REVIEW** whenever `delegate_task` is available or `/bs-run` called you.

## Workflow

Driven by the `review` flow (`flows/review/workflow.json`) via `"{{BS_CLI}}" next --workflow review` (using `"{{BS_CLI}}" tree hash`, `"{{BS_CLI}}" diff target [<target>]`, and `"{{BS_CLI}}" diff cleanup`):

1. **Setup**: resolve `$TARGET_REPO` and read `AGENTS.md` (**Target** (conventions-core)). Record `"{{BS_CLI}}" tree hash`.
2. **Drive `review` State**: run `"{{BS_CLI}}" next --workflow review --host "$HOST_PROVIDER" --reachable "$REACHABLE"` (add `--fact standalone=true` when invoked standalone, `--target "<t>"` if given, plus `--host-model`, `--pairing`, `--reviewer`, `--reviewer-model`, `--plan`), obey every emitted `RULE`, and execute `ACTION`:
   - `run_inline` → read `{{BS_ROLE_REVIEWER}}` and run it inline with `/bs-probe` (`{{BS_PROBE_SKILL}}`) on `<DIFF>` and `<BASE>` in `<WORKDIR>` (`UNTRACKED` in full; `PLAN_FILE: none` unless passed).
   - `dispatch` → route per **Dispatch** (dispatch), run `NEXT_CMD` (`"{{BS_CLI}}" prompt reviewer ...`), and dispatch via `delegate_task`.
3. **Cleanup, Echo & Return**:
   - `PR` emitted → run `"{{BS_CLI}}" diff cleanup <WORKDIR> <PR>`.
   - Rerun `"{{BS_CLI}}" tree hash` and compare with Step 1 (dispatched reviews also verify via **Verify** (dispatch)); apply the `review` `RULE` lines for mismatch handling, missing-section retry, and standalone vs orchestrated output.
