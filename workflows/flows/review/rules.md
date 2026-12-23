# Review Workflow Rules

Judgement and orchestration rules for the `review` workflow (`workflows/flows/review/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Record `{cli} tree hash` before reviewing and re-check after: on hash mismatch undo nothing and list `git status --porcelain` under `### Working Tree Changed` (standalone: still echo findings; orchestrated: PENDING_REVIEW).
- `DIFF_NOTE=last-commit` -> nothing changed against the base, so the last commit is reviewed; say so in the output.
- Clean up any temporary PR worktree via `{cli} diff cleanup {workdir} {pr}` when PR is non-empty.
- Never self-review when delegate_task is available or when orchestrated (route per `{cli} next`: user's `--reviewer`, else active `--tier` key `BS_REVIEWER_HIGH`/`BS_REVIEWER`, else HOST_PROVIDER; unreachable -> PENDING_REVIEW).

## execute-inline

- Only permitted for standalone invocations without delegate_task: read role-reviewer brief and audit DIFF against BASE in WORKDIR (include UNTRACKED files in full).
- Print full findings under `### 🤖 Reviewer Output (inline)` and stop without auto-fixing, committing, pushing, or editing plans/follow-ups.md.

## execute-review

- Missing required reply sections -> re-dispatch once, else report PENDING_REVIEW.
- Standalone: print full findings under `### 🤖 Reviewer Output (<provider>)` and stop without auto-fixing, committing, pushing, or editing plans/follow-ups.md; orchestrated: echo concise summary and return full findings.
