# Local Workflow Rules

Judgement and orchestration rules for the `local` workflow (`workflows/flows/local/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Never review your own diff: every review pass is a fresh T3 Code worker (delegate_task); none reachable -> PENDING_REVIEW.
- One automatic Fix Turn maximum, then the verdict stands locally.
- Pass leads, not conclusions: forward sightings as code and command, never your own verdict.
- Never skip or mask a gate; verify commits/gates (`{cli} verify commits`) before review.
- On `done`, commit any follow-ups first, then run `{cli} verify {mark_reviewed_cmd} --branch "{branch}"`; on `BLOCKED_BY_DEFECTS`, run `{cli} verify mark-blocked --branch "{branch}"`.
- Local-only workflow: never run `git push`, `gh`, or open a PR.

## implement

- Ensure `{branch}` is checked out (from `{base_ref}` for a new branch), record PRE_WORK_SHA, run `prompt`, and dispatch via delegate_task.
- Run Verify (`{cli} verify commits`) after the worker replies before reviewing.

## pass1-review

- Dispatch fresh Code Reviewer via delegate_task using NEXT_CMD (appending implementer Side Sightings/Unconfirmed/Deviations verbatim as leads).
- Run `{cli} review check --pass 1 <reply.md>` (even on LGTM) and re-run `next` with `--fact review_status=<SUMMARY>`. Never reclassify a finding yourself: `review check` decides.

## your-call

- Ask the user once, in one message, about every `YOUR_CALL` item: fix it, or accept it.
- Re-run `{cli} review check --pass 1 --accept "<item>"... <reply.md>` with the accepted ones (keeping that list for Pass 2), then re-run `next` with `--fact review_status=<SUMMARY>` (`clean` or `needs-fix`; the fixer gets the `BLOCKING` and unaccepted `YOUR_CALL` items).

## fix-turn

- Verify commits/gate after the fixer replies, then re-run `next` with `--fact fix_used=true --fact fix_shas=<comma-shas>`.

## pass2-review

- Render the Pass 2 prompt with `--accept "<item>"` for each item accepted in Pass 1.
- Run `{cli} review check --pass 2 --accept "<item>"... <reply.md>` (even on LGTM) with the items accepted in Pass 1, then re-run `next` with `--fact pass2_status=<SUMMARY>` (`clean` or `blocked`).
