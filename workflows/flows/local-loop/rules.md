# Local Loop Workflow Rules

Judgement and orchestration rules for the `local-loop` workflow (`workflows/flows/local-loop/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Never review your own diff: every review pass is a fresh T3 Code worker (delegate_task); none reachable -> PENDING_REVIEW.
- One automatic Fix Turn maximum, then the verdict stands locally.
- Pass leads, not conclusions: forward sightings as code and command, never your own verdict.
- Never skip or mask a gate; verify commits/gates (`{cli} verify commits`) before review.
- Local-only workflow: never run `git push`, `gh`, or open a PR.

## implement

- Ensure `{branch}` exists from `{base_ref}`, record PRE_WORK_SHA, run `prompt`, and dispatch via delegate_task.
- Run Verify (`{cli} verify commits`) after the worker replies before reviewing.

## pass1-review

- Dispatch fresh Code Reviewer via delegate_task using NEXT_CMD (appending implementer Side Sightings/Unconfirmed/Deviations verbatim as leads).
- Run `{cli} review check --pass 1 --base "{base_ref}" <reply.md>` (even on LGTM), then re-run `next` with `--fact review_status=clean` (if no blocking High/Medium findings remain) or `--fact review_status=needs-fix`.

## fix-turn

- Verify commits/gate after the fixer replies, then re-run `next` with `--fact fix_used=true --fact fix_shas=<comma-shas>`.

## pass2-review

- Run `{cli} review check --pass 2 --base "{base_ref}" --fix-shas "{fix_shas}" <reply.md>` (even on LGTM), then re-run `next` with `--fact pass2_status=clean` or `--fact pass2_status=unresolved`.
