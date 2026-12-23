# Bootstrap Orchestrator Dispatch & Verify Conventions

Orchestrator rules for T3 Code worker dispatch and post-worker verification (`/bs-run`, `/bs-review`). Core conventions: `{{BS_CONVENTIONS_CORE}}`; writer rules: `{{BS_CONVENTIONS_WRITER}}`.

## Dispatch
Orchestrated workflows (`/bs-run`, `/bs-review` with `delegate_task`) run every worker role in a fresh **T3 Code child thread (`delegate_task`)** with no chat history, never a native harness subagent. The invoking thread orchestrates every role and waits for each; it never writes, debugs, or finishes task or fix code inline (only mechanical commits like follow-ups or plan headers).
- **Prompts**: generate with `"{{BS_CLI}}" prompt ...` (`NEXT_CMD`); `--extra-file` may pass risks to probe, review questions, or an explicit user decision, never conclusions, suspected verdicts, or implementation summaries.

### Providers, Models & Routing
Providers: `claude`, `agy`, `codex`, `pi`, or `host` (= `HOST_PROVIDER`).
- **`HOST_PROVIDER`**: the provider of the orchestrating T3 Code thread (`agy`, `claude`, `codex`, `pi`, else `host`). Unsure → ask.
- **Orchestrator reachability**: call `orchestrator_capabilities` once per run and pass all available providers as `--reachable <csv>` (including `HOST_PROVIDER` when listed). No `delegate_task` → omit `--reachable` (`role resolve` / `next` reports `PENDING_REVIEW` for orchestrated reviews, stops `/bs-run pr`/`/bs-run local`/`/bs-run exec`; standalone `/bs-review` runs inline).
- **Resolve every role separately via `"{{BS_CLI}}" next` (or `"{{BS_CLI}}" role resolve --host "$HOST_PROVIDER" ...`)** — never reuse one role's output for another or evaluate routing rules by hand:
  - **Forward `--tier` (`low|high`) and role flags (`--implementer`, `--reviewer`, each `<provider>[:<model>][@<effort>]`) ONLY if the user passed them.** Never pick a provider or model yourself: the user's models.env sets the rest, and a fresh `delegate_task` child thread on `HOST_PROVIDER` already satisfies `NO SELF-REVIEW`.
  - Prints `PROVIDER`, `VIA`, `MODEL`, `EFFORT`, `ON_UNAVAILABLE`, `NOTE`. `NOTE` is not `none` → say it in chat.
- **Execute per `VIA`**:
  - `delegate_task`: print the **Verify** → Notify line, then dispatch a fresh child thread via `delegate_task` with `PROVIDER`, `MODEL` (omit when `none`), `EFFORT` (when supported), `isolation="shared"` (never `"worktree"`), and `mode="wait"` (never reuse an earlier round's thread).
    - `mode="wait"` timing out (~45 s) while the child runs is normal: wait for its completion notification. Never re-dispatch, poll, or pass a delegate id to `t3_background_wait`.
  - `pending-review`: report `PENDING_REVIEW`.
- **Rejected or unavailable model/provider**: never substitute silently; follow `ON_UNAVAILABLE` (`stop` stops and reports; `pending-review` reports `PENDING_REVIEW`).

### Verify
1. **Notify**: before dispatching, print `> 🤖 **Dispatching <Role>** to <provider> (<model>). Waiting for completion...` and note the time (`date +%s`). For writers (`Implementer`, `Defect Fixer`), also note `PRE_WORK_SHA="$(git rev-parse HEAD)"`.
2. **Echo** (concise; the child thread and PR body keep the details): under `### 🤖 <Role> Output (<provider>, <M> min)`:
   - Reviews: verdict, every `Blocking` finding (with its `(your call: …)` tag), `Follow-up` one-liners, and a probe count.
   - Implementation or fix: commit hashes + one-line summaries, gate line, and any `### Deviations`, `### Side Sightings`, `### Unconfirmed`, `### Tests Changed`, and `### Gate Changes`.
3. **Check implementer and `Defect Fixer` commits** via `"{{BS_CLI}}" verify commits`:
   - Pass the real final reply: a reply that looks cut off or yielded early (e.g. `"Waiting for …"`, no gate line, sections split across messages) → read the child thread (`t3_thread_read`) first. The same holds for reviews (step 4).
   ```bash
   "{{BS_CLI}}" verify commits --branch "$WORKING_BRANCH" --base "$BASE" \
     --role <implementer|fixer> [--plan "$PLAN_FILE"] --since "$PRE_WORK_SHA" \
     --gate-line "<last line of reply>" [--unconfirmed]
   ```
   - Always pass `--since "$PRE_WORK_SHA"` so checks scope to the worker's own commits, and `--plan "$PLAN_FILE"` for plan tasks (allows **Task gate**).
   - Pass `--unconfirmed` if the reply says elsewhere a required gate command did not run (e.g. under `### Unconfirmed`), or omits any required command from its reported results — never downgrade to `lint-and-tests`.
   - Gate per `GATE` (**Gate runs** (conventions-writer)), then if exit 0 run `"{{BS_CLI}}" verify mark-gated --branch "$WORKING_BRANCH"` so `next` sees HEAD passed the orchestrator gate:
     - `lint-only` → run only the **Lint** command.
     - `lint-and-tests` → run the **Lint** command and the task's `Test:` files (`Defect Fixer`: the test files in `FILES`).
     - `full-gate` → report `REASON` in chat and run summaries (`sha-mismatch`, `missing-gate-line`, `non-zero-or-incomplete`, `unconfirmed`, `task-gate-needs-plan`), then run the **Full gate** yourself.
   - Never skip or mask the gate's exit code. You cannot run a command either (e.g. no browsers) → stop and report it; never merge or mark a PR ready on a partial gate.
4. **Check reviews**:
   - Check the tree: HEAD must still be `$WORKING_BRANCH`, `git status --porcelain` clean, and `.probes/` absent (`[ ! -e .probes ]`; standalone `/bs-review` uses `tree hash` instead).
   - Verify the expected reply sections are present (`review check` checks this too).
5. **On a mismatch or a red gate**: Implementation → stop and report; Review → re-dispatch once, then `PENDING_REVIEW`.
6. **Interrupted worker**: a delegated writer stopped before its final reply leaving uncommitted changes (or `bs next` hit `dirty_tree` / `interrupted_worker`):
   - Never edit, stage, stash, discard, or commit its uncommitted work yourself, and never offer to finish the task inline.
   - Record `git log --oneline "origin/$BASE_BRANCH"..HEAD` and `git status --porcelain`, report the state (and child thread, if any), and ask per **User prompts** (conventions-core) with three options: (1) keep WIP and dispatch a fresh worker (`--fact resume_wip=true`, or `resume_wip=implementer` / `resume_wip=fixer` when commits already exist — plus `--fact user_granted=true` after `BLOCKED_BY_DEFECTS`), (2) discard WIP (with explicit user confirmation) and start fresh, or (3) stop and leave as-is.
7. **Implementer stopped for a user decision** (e.g. a plan's "stop and report" condition): ask the user per **User prompts** (conventions-core), then dispatch a fresh `Implementer` via `"{{BS_CLI}}" prompt implementer` with their answer in `--extra-file` (add `--resume-wip` if uncommitted WIP was kept; dispatch this directly if the earlier worker already committed partial work before stopping), run **Verify** (dispatch), and continue with `bs next`.
