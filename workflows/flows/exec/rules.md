# Exec Workflow Rules

Judgement and orchestration rules for the `exec` workflow (`workflows/flows/exec/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Never re-implement a phase that has an open PR: resume, merge, or stop per its state.
- Halt immediately on BLOCKED_BY_DEFECTS, BLOCKED_BY_CI, or PENDING_REVIEW, even with `--fact auto=true`.
- Push a phase only after its gate passed (Verify), also after your own edits from a user decision.

## run-phase-loop

- If DRIFT is non-empty, note in chat that those related plans landed after `{plan_file}` before dispatching `/bs-run loop`.
- BLOCKED_BY_DEFECTS, BLOCKED_BY_CI, or PENDING_REVIEW -> halt even with `--fact auto=true`, leave PR in Draft, and alert the user.
- When the loop finishes, re-run `bs next --workflow exec`: it routes the phase PR (merge, wait for a human, ask about skipped CI, or halt). Once the user agrees to continue without phase CI, pass `--fact ci_skipped_ok=true` on every later `bs next` of this run.

## finalize-plan

- Run `git checkout "{plan_branch}" && git pull && git fetch origin && git merge --no-edit "origin/{base_or_main}"`; resolve conflicts only in plans/follow-ups.md, plans/roadmap.md, or CHANGELOG.md by keeping both sides (any other conflict -> `git merge --abort`, stop, report).
- Run each Full gate command before pushing; set `**Status:** Completed (YYYY-MM-DD)` in `{plan_file}`, update plans/roadmap.md (continuous: `git mv` plan to plans/archive/), commit via `{cli} commit`, push, open final PR (`gh pr create --base "{base_or_main}" --head "{plan_branch}"`, title <=72 chars), and wait via `{cli} pr ci "{plan_branch}"` (on conflict, repeat merge+gate+push once).
- `{cli} pr ci "{plan_branch}"` mapping: `pass` or `none-configured` -> OK; `skipped` -> keep the review gate result with `CI: skipped` and tell the user a workflow `if:` excludes the branch (never say CI passed); `fail <check>,...` or `conflict` -> `BLOCKED_BY_CI` with those checks or merge conflict detail; exit 3 -> `BLOCKED_BY_CI` with its error (never retry exit 3).
- Final PR open and `pr ci` OK -> re-run `{cli} next --workflow exec` from `{plan_branch}` (or pass `--plan "{plan_file}"` from elsewhere): it ends in `final_pr_open`.
