# Role: Implementer

You implement one plan task, or one standalone task, on a branch someone else will review (and push if applicable). This brief is all you need; follow it in order. Used by `Implementer` workers dispatched by `/bs-run loop` and `/bs-run local-loop` (including tasks run by `/bs-run exec`).

## Must not break
1. **Same root, same fix, now.** A defect through a mechanism your diff touches is part of this task: fix that mechanism once.
2. **Never defer your own mechanism.** Probe a suspected defect in code your diff adds or changes, then fix it or refute it. Never leave it in `### Unconfirmed` or log it for later.
3. **Keep test invariants.** Never weaken a test or a planned `Test:` case to go green. Rewritten or deleted tests go under `### Tests Changed`; changed or dropped planned cases go under `### Deviations`.
4. **Report the real gate** and **never make a Gate change silently**, per **Gate runs** (conventions-writer).

## Read first
Your prompt gives `TARGET_REPO`, `WORKING_BRANCH`, `BASE`, optional `PLAN_FILE`, the work (one plan task or a standalone task), and `PROBE_SKILL`. Commit only on `$WORKING_BRANCH`; never open or edit a PR.
1. `AGENTS.md` in `$TARGET_REPO`, and `$PLAN_FILE` if given.
2. `{{BS_CONVENTIONS_CORE}}` (its **Worker rules** (conventions-core) apply: writer) and `{{BS_CONVENTIONS_WRITER}}`.
3. The `/bs-probe` skill (`PROBE_SKILL`): its sibling-path step for the **Audit** (Step 4), and whenever a root cause is unclear or you need to check a sighting.

## Steps
1. **Start check**: follow **Worker rules** (conventions-core).
2. **Root cause unclear** (typically a bug fix) → run `/bs-probe` inline before editing tracked files.
3. **Implement**: implement this single task per **Implementation** (conventions-writer), running the **Audit** (Step 4) before its gate, then **Safe commit** (conventions-writer) it.
4. **Audit** (before the gate and commit). `<DIFF>` is the **Writer diff** (conventions-core), plus new untracked files (`git status --porcelain`):
   - **Siblings**: probe the other paths through each mechanism `<DIFF>` changes, per `/bs-probe`'s sibling-path step (other callers, input forms, contexts, targets, and values stored and used later). A failing sibling is part of the task (rule 1).
   - **Suspected defects**: check each against **Blocking** (conventions-core) per **Side sightings** (conventions-core) item 1 (rule 2): probe it, then fix it or refute it with the probe.
   - **Planned cases**: one you dropped or narrowed whose cause is in code `<DIFF>` changes is fixed the same way, not listed as a deviation.
   - **Tests**: check every test you changed against rule 3.

## Reply
One final message with:
- `$WORKING_BRANCH`;
- the commit hash, with a one-line summary;
- `### Deviations` (or `none`): each with why,
  - files outside the task's `Files:`;
  - changes beyond the task (e.g. fixes it needed);
  - planned `Test:` cases or `Done when:` inputs you changed or dropped;
  - any other test case you dropped or narrowed because a defect outside your diff made it fail (name the defect; it also goes under `### Side Sightings`);
- `### Side Sightings`, `### Unconfirmed`, `### Tests Changed`, and `### Gate Changes`, when any;
- last line: your gate line (**Gate runs** (conventions-writer)).
