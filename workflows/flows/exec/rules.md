# Exec Workflow Rules

Judgement and orchestration rules for the `exec` workflow (`workflows/flows/exec/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Every unchecked task runs in a fresh `local` workflow (fresh implementer + fresh reviewer) directly on `{plan_branch}`: no phase branches or intermediate PRs.
- Never skip review for unreviewed commits on `{plan_branch}`: `exec` resumes `local` until `verify mark-reviewed` records the review pass.
- On the default `low` tier, when `BS_REVIEWER_HIGH` is configured, all checked tasks are followed by one holistic `final_review` cycle at `--tier high` over the full plan diff (`origin/{base_or_main}...HEAD`) before `finalize_plan`; never skip it until `verify mark-final-reviewed` records HEAD.
- Halt immediately on BLOCKED_BY_DEFECTS, BLOCKED_BY_CI, or PENDING_REVIEW.
- Never skip or mask the Full gate in `finalize_plan`; push `{plan_branch}` only after it passes.

## run-task

- If DRIFT is non-empty, note in chat that those related plans landed after `{plan_file}` before dispatching the task.
- Drive `/bs-run local` using NEXT_CMD, keeping `--plan "{plan_file}"{task_id_flag} --since "{task_since}"{tier_flag}` on every `next` call of this task so review, verification, and tier routing stay scoped to this task.
- BLOCKED_BY_DEFECTS -> run `"{cli}" verify mark-blocked --branch "{plan_branch}"`, report `{task_line}` on `{plan_branch}` (since `{task_since_short}`) and the findings, and stop.
- PENDING_REVIEW -> leave review unrecorded so the next run resumes review, report `{task_line}` on `{plan_branch}`, and stop.
- When `local` finishes in `done` (after committing any follow-ups and running `"{cli}" verify mark-reviewed --branch "{plan_branch}"`), re-run `"{cli}" next --workflow exec{tier_flag}` to advance to the next unchecked task, `final_review`, or `finalize_plan`.

## final-review

- Drive `/bs-run local` using NEXT_CMD, keeping `--plan "{plan_file}" --tier high --fact final_review=true` (and no `--since` / `--task-id`) on every `next` call of this cycle so the high-tier reviewer (`BS_REVIEWER_HIGH`) audits the full `origin/{base_or_main}...HEAD` plan diff and fixes run on the high-tier implementer.
- Forward `--host`, `--host-model`, `--reachable` (never forward a `low`-tier `--reviewer`/`--implementer` override into `final_review`).
- BLOCKED_BY_DEFECTS -> run `"{cli}" verify mark-blocked --branch "{plan_branch}"`, report end-of-plan final review findings on `{plan_branch}`, and stop.
- PENDING_REVIEW -> leave final review unrecorded so the next run resumes it, report `{final_reviewer}` unreachable on `{plan_branch}`, and stop.
- When `local` finishes in `done` (after committing any follow-ups and running `"{cli}" verify mark-final-reviewed --branch "{plan_branch}"`), re-run `"{cli}" next --workflow exec` to advance to `finalize_plan`.

## finalize-plan

- Run `git checkout "{plan_branch}" && git pull && git fetch origin && git merge --no-edit "origin/{base_or_main}"`; resolve conflicts only in plans/follow-ups.md, plans/roadmap.md, or CHANGELOG.md by keeping both sides (any other conflict -> `git merge --abort`, stop, report).
- Run each Full gate command before pushing; set `**Status:** Completed (YYYY-MM-DD)` in `{plan_file}`, update plans/roadmap.md (continuous: `git mv` plan to plans/archive/), commit via `{cli} commit`, push, build the PR body via `{cli} pr body --final` (1-3 plain sentences for people in `<summary.md>` and one `--gate` per Full gate command), open the final PR (`gh pr create --base "{base_or_main}" --head "{plan_branch}" --body-file <body.md>`, title <=72 chars), and wait via `{cli} pr ci "{plan_branch}"` (on conflict, repeat merge+gate+push once).
- `{cli} pr ci "{plan_branch}"` mapping: `pass` or `none-configured` -> OK; `skipped` -> report `CI: skipped` and tell the user a workflow `if:` excludes the branch (never say CI passed); `fail <check>,...` or `conflict` -> `BLOCKED_BY_CI` with those checks or merge conflict detail; exit 3 -> `BLOCKED_BY_CI` with its error (never retry exit 3).
- Final PR open and `pr ci` OK -> re-run `{cli} next --workflow exec{tier_flag}` from `{plan_branch}` (or pass `--plan "{plan_file}"` from elsewhere): it ends in `final_pr_open`.
