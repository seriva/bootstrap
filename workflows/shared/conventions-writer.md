# Bootstrap Writer Conventions

Writer-only rules for `Implementer`, `Defect Fixer`, `/bs-task`, and orchestrators committing follow-ups or finalizing plans. Core terms, worker rules, probes, people docs, and follow-ups live in `{{BS_CONVENTIONS_CORE}}`.

## Implementation
How a task is implemented (`/bs-task`, `Implementer`, `Defect Fixer`):
1. **Plan task already done?** Before writing tests for `Task <id>`, check whether its `Done when:` already holds (an earlier task or prerequisite plan may have landed it). If it does:
   1. Add only the tests it still lacks.
   2. Run them in a **Base checkout** (conventions-core) of `<BASE>`: they fail there when an earlier task in this plan did the work, and pass when a prerequisite plan did.
   3. Say which case it was in your report, and tick the task. Do not re-implement it.
2. **Tests first**: write failing tests first (TDD) when applicable. For a plan task `Task <id>`, write them in its `Test:` file(s), targeting only its `Files:`, `Spec:`, and `Done when:`.
   - Write the planned cases as given.
   - A planned case fails for a reason the task did not name → never swap it for one that passes. Find the mechanism (**Side sightings** (conventions-core)) and list the case under `### Deviations`.
3. **Implement** the minimal fix or feature within the `AGENTS.md` boundaries.
4. **Existing tests**: when you rewrite or delete one:
   - Keep a test for the invariant it protected. Never weaken it just to go green.
   - List it under `### Tests Changed` in your reply: the test, its invariant, and what covers it now (or why the invariant is gone).
5. **Finish**:
   - Plan task → check off `- [x] Task <id>` in `$PLAN_FILE`, apply **People docs** (conventions-core) if user-facing behaviour or docs changed, then run the **Task gate** per **Gate runs** until green.
   - Standalone task or standalone fix → apply **People docs** (conventions-core), then run the **Full gate** (docs-only review fix: **Docs gate**) per **Gate runs** until green.

## Gate runs
**Full gate**: the `AGENTS.md` **Format**, **Lint**, and **Test** commands as written (none listed: **Pre-commit gate**). Used by standalone tasks, standalone fixes, and `/bs-run exec`'s `finalize_plan` across the whole plan before pushing.
**Task gate**: the `AGENTS.md` **Format** and **Lint** commands plus the task's `Test:` file(s) (or unit tests if none is named), for a plan task or its review fix.
**Docs gate**: the **Format** and **Lint** commands only, for a docs-only review fix whose every changed file is `CHANGELOG.md`, `README.md`, or under `docs/` (no code, tests, or config).

1. **Run**:
   - Run each gate command on its own via `"{{BS_CLI}}" gate run`, never `&&`-chained together or in a shell loop, and never piped through `tail`/`grep`/`tee`:
     - Simple command: `"{{BS_CLI}}" gate run -- <cmd> [args...]`
     - Compound command from `AGENTS.md` (e.g. `npm test && npm run test:e2e`): `"{{BS_CLI}}" gate run -c "<command>"`
   - It logs the full output and prints `exit=<rc> secs=<S> log=<path>`.
   - Run in the foreground with your tool's longest timeout (e.g. Claude Code Bash `timeout: 600000`). Only a command that can outlast it goes to the background, and then you block in-turn until `^exit=` appears in its log (**Worker rules** (conventions-core)).
2. **Result**:
   - `exit=0` is green. Anything else is red, timeouts and "host load" included.
   - Warnings your diff causes are yours to fix, also off its lines (e.g. an import it left unused).
   - Only warnings already on the base are pre-existing. Leave them, and never report them as sightings or follow-ups.
   - **Gate changes**: a **Gate change** (conventions-core) is never a silent way to green.
     - First look for a code change that passes the gate as it is.
     - None → make the narrowest change, and list it under `### Gate Changes` in your reply: the file, what it stops checking, the failing output that forced it, and why no code change avoids it.
     - The user decides whether it stays (per `/bs-run pr` and `/bs-run local` review rules).
3. **Report**: implementers and `Defect Fixer` end their reply with:
   - Standalone task or fix: `Full gate: exit <N> @ <short-sha> (<S>s)`
   - Plan task or its fix (`PLAN_FILE` set): `Task gate: exit <N> @ <short-sha> (<S>s)`
   - Docs-only `Defect Fixer`: `Docs gate: exit <N> @ <short-sha> (<S>s)`
   - It covers every command of that gate, each sub-command included (e.g. both halves of `npm test && npm run test:e2e` for Full gate).
   - A command you could not run (missing browser, service, or tool) → `<Gate>: incomplete (<command>: <reason>) @ <short-sha>`, never `exit 0`.
   - `<S>`: the summed `secs` reported by `"{{BS_CLI}}" gate run`.
   - `<short-sha>`: HEAD right after committing the gated tree.
   - Docs-only edits between the gate and the commit are fine when the commit hook passes.

## Safe commit
- **`PRE_DIRTY`**: paths that were dirty when a standalone `/bs-task` started (its Step 1). Empty for `/bs-run pr`, `/bs-run local`, and `/bs-run exec`.
  - Never stage, unstage, restore, or delete them.
  - Leave the user's staged changes alone.
- **`<suite>`**: the `lefthook.yml` suite command (scaffold: `test`).

1. **Stage** (`"{{BS_CLI}}" commit` never stages):
   - `PRE_DIRTY` empty → `git add -A`.
   - A task file is in `PRE_DIRTY` (mixed with the user's edits) → do NOT commit. Report it with a suggested message and stop.
   - Otherwise → `git add -- <task-files>`.
2. **Gate**:
   - Plan task or its fix: the **Task gate** (docs-only review fix: the **Docs gate**).
   - Standalone task or fix: the **Full gate** (docs-only review fix: the **Docs gate**).
   - Docs-only commits (follow-ups, release notes): the commit hook alone (without `lefthook.yml`: format and lint).
3. **Commit**: `"{{BS_CLI}}" commit [--only] --exclude-hook <suite> -m "<subject>" [-m "<body>"] -- <allowed>...`, paths repo-root-relative. `<allowed>` is:
   - `PRE_DIRTY` not empty: pass `--only`, and only the task's files.
   - Plan task: its `Files:` and tests, `$PLAN_FILE`, `CHANGELOG.md`, `README.md`, `docs/`.
   - Standalone: only the files the task needed (`plans/follow-ups.md` for its **Side sightings** (conventions-core)).
   - `Defect Fixer`: the files the findings or their shared mechanism need, plus tests and the **People docs** (conventions-core) files its change needs.
4. **Subject** (`bs commit` rejects one over 72 chars; shorten only the `<summary>`):
   - Plan task: `feat(<plan-slug>): [<id>] <summary>`.
   - Standalone task: `<type>[(<scope>)]: <summary>`, scope per **Commits & PR Titles** (AGENTS.md).
