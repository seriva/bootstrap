# Bootstrap Orchestrator Dispatch, States & CI Conventions

Orchestrator rules for `/bs-run exec`, `/bs-run loop`, and `/bs-review` (plus **Plan** state for `/bs-plan`). Core conventions: `{{BS_CONVENTIONS_CORE}}`; writer rules: `{{BS_CONVENTIONS_WRITER}}`.

## States
Use `"{{BS_CLI}}" next --workflow <exec|loop|review>` to resolve live git/plan/PR state and the exact next action (`--json` for structured output; `"{{BS_CLI}}" schema --workflow <name>` shows the full state graph).

### Plan
Run `"{{BS_CLI}}" plan state <plan-file>` on the plan branch. It prints one of:
- `open <N> <checked>/<total>`: Phase N is next.
- `finishing <total>/<total>`: all tasks checked; only then run `finalize_plan` (`exec` schema).
- `closed`: `Completed` or archived; never append phases.

`"{{BS_CLI}}" plan state active` lists the open and finishing plans.

### Review run
`"{{BS_CLI}}" review state <branch>` prints `<state> <base-branch>`, or `none` (no PR).
- **In review**: `in-review` or `fix-used` (draft still showing the review placeholder; `fix-used` once the one Fix Turn is spent).
- **Gated**: `gated:<GATE>` (draft) or `ready`.
- Any other state: nothing to resume.
- **Triage state**: `"{{BS_CLI}}" review record <branch> ...` persists passes, fix SHAs, `fix-used`, deferred items, and kept gate changes in a hidden PR-body block; `"{{BS_CLI}}" review get <branch>` reads them back across passes and resumed sessions.

## Dispatch
Orchestrated workflows (`/bs-run exec`, `/bs-run loop`, `/bs-review`) dispatch every worker role through **T3 Code (`delegate_task`)** — never native harness subagents.
- **"Spawn worker `<Role>`"** means a fresh T3 Code child thread (zero chat history) routed per **Providers, Models & Routing** below.
- **Who orchestrates**: the invoking thread orchestrates every role and always waits for the result. Workers never spawn workers.
- **Prompts**: generate with `"{{BS_CLI}}" prompt <implementer|phase-implementer|reviewer|fixer|verifier> ...` so paths, base refs, `FIX_SHAS`, `DEFERRED`, and `KEPT_GATE` are auto-filled cleanly.
- **What you may add to a prompt** (`--extra-file`): risks to probe, and questions for a review. Never conclusions, a suspected verdict, or how the code was implemented.

### Providers, Models & Routing
Providers: `claude`, `agy`, `codex`, `pi`, or `host` (= `HOST_PROVIDER`).
- **`HOST_PROVIDER`**: the provider of the orchestrating T3 Code thread (`agy`, `claude`, `codex`, `pi`, else `host`). Unsure → ask.
- **Orchestrator reachability**: call `orchestrator_capabilities` once per run and pass all available providers as `--reachable <csv>` (including `HOST_PROVIDER` when listed). No `delegate_task` → omit `--reachable` (`role resolve` / `next` reports `PENDING_REVIEW` for orchestrated reviews, stops `/bs-run loop`/`/bs-run exec`; standalone `/bs-review` runs inline).
- **Resolve every role separately via `"{{BS_CLI}}" role resolve`** (or pass `--host` / `--reachable` to `next`; never reuse one role's output for another or evaluate routing rules by hand):
  ```bash
  "{{BS_CLI}}" role resolve --host "$HOST_PROVIDER" --host-model "<session-model>" \
    --role <implementer|phase-implementer|fixer|reviewer> \
    [--pairing] [--implementer <p>] [--reviewer <p>] \
    [--implementer-model <m>] [--reviewer-model <m>] \
    [--reachable "<csv>"]
  ```
  - **Forward role/model flags (`--pairing`, `--implementer`, `--reviewer`, `--implementer-model`, `--reviewer-model`) ONLY if the user passed them.** Never add `--pairing` or pick another provider yourself: a fresh `delegate_task` child thread on `HOST_PROVIDER` already satisfies `NO SELF-REVIEW`.
  - Prints `PROVIDER`, `VIA`, `MODEL`, `EFFORT`, `ON_UNAVAILABLE`, `NOTE`. `NOTE` is not `none` → say it in chat.
- **Execute per `VIA`**:
  - `delegate_task`: print the **Verify** → Notify line, then dispatch a fresh child thread via `delegate_task` with `PROVIDER`, `MODEL`, `EFFORT` (when supported), `isolation="shared"` (never `"worktree"`), and `mode="wait"` (never reuse an earlier round's thread).
    - `mode="wait"` timing out (~45 s) while the child runs is normal: wait for its completion notification. Never re-dispatch, poll, or pass a delegate id to `t3_background_wait`.
  - `pending-review`: report `PENDING_REVIEW`.
- **Rejected or unavailable model/provider**: never substitute silently; follow `ON_UNAVAILABLE` (`fallback:delegate_task:<model>` notes in chat and retries with `<model>`; `stop` stops and reports; `pending-review` reports `PENDING_REVIEW`).

### Verify
1. **Notify**: before dispatching, print `> 🤖 **Dispatching <Role>** to <provider> (<model>). Waiting for completion...` and note the time (`date +%s`). For writers (`Implementer`, `Defect Fixer`), also note `PRE_WORK_SHA="$(git rev-parse HEAD)"`.
2. **Echo** (concise; the child thread and PR body keep the details): under `### 🤖 <Role> Output (<provider>, <M> min)`:
   - Reviews: verdict, every `High`/`Medium`/`Unresolved`/`Missed` finding, `Out of Scope` one-liners, and a probe count.
   - Implementation or fix: commit hashes + one-line summaries, gate line, and any `### Deviations`, `### Side Sightings`, `### Unconfirmed`, `### Tests Changed`, and `### Gate Changes`.
3. **Check implementer and `Defect Fixer` commits** via `"{{BS_CLI}}" verify commits`:
   - Pass the real final reply: a reply that looks cut off or yielded early (e.g. `"Waiting for …"`, no gate line, sections split across messages) → read the child thread (`t3_thread_read`) first. The same holds for reviews (step 4).
   ```bash
   "{{BS_CLI}}" verify commits --branch "$WORKING_BRANCH" --base "$BASE_BRANCH" \
     --role <implementer|fixer> --since "$PRE_WORK_SHA" \
     --gate-line "<last line of reply>" [--unconfirmed]
   ```
   - Always pass `--since "$PRE_WORK_SHA"` so checks scope to the worker's own commits.
   - Pass `--unconfirmed` if the reply says elsewhere a Full-gate command did not run (e.g. under `### Unconfirmed`), or omits any `AGENTS.md` Full-gate command (e.g. `test:e2e`) from its reported results — never downgrade to `lint-and-tests`.
   - Gate per `GATE` (**Gate runs** (conventions-writer)), then if exit 0 run `"{{BS_CLI}}" verify mark-gated --branch "$WORKING_BRANCH"` so `next` sees HEAD passed the orchestrator gate:
     - `lint-only` → run only the **Lint** command.
     - `lint-and-tests` → run the **Lint** command and the `Test:` files of the phase's tasks (`Defect Fixer`: the test files in `FILES`).
     - `full-gate` → report `REASON` in chat and run summaries (`sha-mismatch`, `missing-gate-line`, `non-zero-or-incomplete`, `unconfirmed`), then run the **Full gate** yourself.
   - Never skip or mask the gate's exit code. You cannot run a command either (e.g. no browsers) → stop and report it; never merge or mark a PR ready on a partial gate.
4. **Check reviews**:
   - Check the tree: HEAD must still be `$WORKING_BRANCH`, `git status --porcelain` clean, and `.probes/` absent (`[ ! -e .probes ]`; standalone `/bs-review` uses `tree hash` instead).
   - Verify the expected reply sections are present (`review check` checks this too).
5. **Comparing revisions**: never check out another revision into the working tree; use `"{{BS_CLI}}" worktree add`.
6. **On a mismatch or a red gate**: Implementation → stop and report; Review → re-dispatch once, then `PENDING_REVIEW`.
7. **Interrupted worker**: a delegated writer stopped before its final reply leaving uncommitted changes:
   - Never edit, stage, stash, discard, or commit its uncommitted work yourself.
   - Record `git log --oneline "origin/$BASE_BRANCH"..HEAD` and `git status --porcelain`, report the state (and child thread) to the user, and stop.
8. **Implementer stopped for a user decision** (e.g. a plan's "stop and report" condition): ask the user, even with `--auto`. To apply their answer: edit on `$WORKING_BRANCH`, **Safe commit** (conventions-writer) it, run the **Full gate** yourself, and mark gated (`verify mark-gated`) before pushing to the Draft PR.

## CI wait
Every PR waits, phase PRs included.
- `/bs-run loop` PRs: `"{{BS_CLI}}" review ci` runs this wait and applies the mapping below itself.
- The final plan PR (`finalize_plan`): run `"{{BS_CLI}}" pr ci "<branch>"` yourself; it prints:
  - `pass` or `none-configured`: not a failure.
  - `skipped`: every check skipped (CI did not test this PR). Keep the review gate result with `CI: skipped`; tell the user a workflow `if:` excludes the branch, never say CI passed.
  - `fail <check>,…` or `conflict` → `BLOCKED_BY_CI` with those checks, or with `merge conflict with <base>`.
  - Exit 3 (gh still failing after its own retries, e.g. no PR) → `BLOCKED_BY_CI` with its error; never retry it yourself.
