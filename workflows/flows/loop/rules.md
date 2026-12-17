# Loop Workflow Rules

Judgement and orchestration rules for the `loop` workflow (`workflows/flows/loop/workflow.json`), emitted as `RULE` lines by `bs next`.

## workflow

- Never review your own diff: every review pass is a fresh T3 Code worker (delegate_task); none reachable -> PENDING_REVIEW.
- One Fix Turn, then the verdict stands; another Fix Turn only when the user explicitly grants one (`--fact user_granted=true`).
- Pass leads, not conclusions: forward sightings as code and command, never your own verdict.
- Never skip or mask a gate; never push an implementer's commits before Verify (`{cli} verify commits`).
- Review always branches from and diffs against `origin/{base}`.
- Non-trivial standalone task with empty `{cli} plan state active` -> run /bs-plan and stop instead of starting a loop.

## implement

- Ensure `{branch}` exists from `origin/{base}` (create missing with `git checkout --no-track -b "{branch}" "origin/{base}"`), record PRE_WORK_SHA, then run `prompt` and dispatch via delegate_task.
- Run Verify (`{cli} verify commits`) after the worker replies before pushing or opening a PR.

## open-draft-pr

- Write the PR body only via `{cli} pr body`: put 1-3 plain sentences for people (what changed and why, no internal jargon) in `<summary.md>`, pass the implementer's final reply verbatim as `<reply.md>`, and add one `--gate` per gate you ran in Verify (command and result). Never hand-write or drop its sections.
- Never edit the PR body afterwards except via `{cli} review set`, `{cli} review record`, and `{cli} review ci`.

## pass1-review

- Run /bs-review via delegate_task against `origin/{base}`, appending implementer Side Sightings, Unconfirmed, Deviations, Tests Changed, and Gate Changes verbatim as leads.
- Always run `{cli} review check --pass 1 <reply.md>` (even on LGTM) and re-run `next` with `--fact triage_status=<SUMMARY>`. Never reclassify, drop, or promote a finding yourself: the reviewer sorts, `review check` decides.

## your-call

- Ask the user once, in one message (even with auto-merge enabled), about every `YOUR_CALL` item: fix it, or accept it.
- For each accepted item run `{cli} review record "{branch}" --accept "<item>"`; then re-run `{cli} review check --pass 1 --accept "<item>"... <reply.md>` and re-run `next` with `--fact triage_status=<SUMMARY>`.

## pass2-review

- Always run `{cli} review check --pass {pass_num} --accept "<item>"... <reply.md>` (even on LGTM), passing every accepted item from `{cli} review get "{branch}"`, then re-run `next` with `--fact pass2_status=<SUMMARY>`.

## finalize-followups

- Run `{cli} review followups "{branch}" <reply.md>...` with every review reply of this PR; when `FOLLOW_UPS_ADDED` is not 0, commit `plans/follow-ups.md` (`docs(<scope>): record review follow-ups`) via `{cli} commit` and push.
- Write the PR report to a temp file (`bs review set` puts it under `## Review Status`; keep these headings): `### Findings` (Blocking, Follow-up, and Nit, each `None` when empty) and `### Resolution` (fix commit hashes or `None required`; `Accepted: <item>` or `None`; `Follow-ups: <N> recorded in plans/follow-ups.md` or `None`), then a collapsed `<details><summary>Probes</summary>` block with the reviewers' probes.
- Apply PR_UPDATE_MODE: `replace_placeholder` -> `{cli} review set` with `<report.md>`; `comment_then_set` -> `gh pr comment --body-file <report.md>`, then `{cli} review set` without `<report.md>`.
- Only when REVIEW_STATUS=PASSED, then run `{cli} review ci "{branch}" "<passes>"`; on BLOCKED_BY_DEFECTS, never run it: leave the PR in Draft and alert the user.
