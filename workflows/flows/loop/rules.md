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

## pass1-review

- Run /bs-review via delegate_task against `origin/{base}`, appending implementer Side Sightings, Unconfirmed, Deviations, Tests Changed, and Gate Changes verbatim as leads.
- Always run `{cli} review check --pass 1 --base "origin/{base}" <reply.md>` (even on LGTM).
- Targeted: $TASK, Done when:, or Test: targets that bug or feature (an incomplete sibling), so it is never auto-recorded as (pre-existing).
- Same-root check (Pass 1): inspect SUSPECT_OWNED, behavioural Low, skipped sightings, and diff additions to plans/follow-ups.md; promote a candidate to Medium if its repro runs through a High/Medium finding's mechanism or Owned code (even on BASE or plan-prescribed). Never demote a finding yourself.
- Auto-record (pre-existing) (even on SUMMARY=clean; never ask): mark non-Targeted Pre-existing findings (pre-existing), name each in chat, and persist via `{cli} review record "{branch}" --pass "Pass 1" --defer "<item>"`.
- User decisions (ask once in one message, even with auto-merge enabled; only other way a finding leaves the Fix Turn; persist --defer / --keep-gate): Plan design -> fix now or record; Gate change -> fix code & revert gate change or keep it; Plan impact (phases: unpromoted Out of Scope, behavioural Low, or sighting breaking a later phase / forcing a dropped Deviations test) -> fix now as Medium or record.
- Re-run `next` with `--fact triage_status=<clean|docs-only|needs-fix>` (docs-only only when every remaining High/Medium is a People docs edit with a suggested rewrite).

## pass2-review

- Always run `{cli} review check --pass {pass_num} --base "origin/{base}" --fix-shas "{fix_shas}" <reply.md>` (even on LGTM); include prior fix attempts via `--extra-file`.
- Pass 2+ (terminal): move fix regressions and partial fixes to Unresolved, other Owned items to Missed (appending (pre-existing) if pre-existing on `origin/{base}`), auto-record PRE_EXISTING, then re-run `next` with `--fact pass2_status=<clean|unresolved|missed>`.

## finalize-followups

- Read `{cli} review get "{branch}"`, append DEFERRED items, unpromoted Out of Scope, behavioural Low, and confirmed sightings to plans/follow-ups.md, commit (`docs(<scope>): record review follow-ups`), and push if changed.
- Write PR report (with `<details>` probes) to a temp file and run `{cli} review set` (or `gh pr comment` first when PR_UPDATE_MODE=comment_then_set). Only when REVIEW_STATUS=PASSED, then run `{cli} review ci "{branch}" "<passes>"`; on BLOCKED_BY_DEFECTS, never run it: leave the PR in Draft and alert the user.
