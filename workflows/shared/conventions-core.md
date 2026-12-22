# Bootstrap Core Conventions

Shared conventions referenced by all `bs-*` skills and role briefs. Writer rules live in `{{BS_CONVENTIONS_WRITER}}`; orchestrator dispatch and verify rules live in `{{BS_DISPATCH}}`.

## Terms
Every `bs-*` doc and role brief uses these words and placeholders in exactly this sense.
- **Notation**: `$VAR` is a value from your prompt or an earlier step (`$TARGET_REPO`, `$WORKING_BRANCH`, `$BASE`, `$PLAN_FILE`; prompts name them without `$`). `<…>` is a value you fill in; `<BASE>` is the ref or commit diffed against (`origin/$BASE_BRANCH` in `pr`, the given `BASE` ref/SHA in `local`).
- **Writer diff**: what a writer's own changes are: `git diff "$(git merge-base "<BASE>" HEAD)"`, which includes uncommitted edits; standalone `/bs-task` uses `git diff HEAD` plus its task commits. Reviewers judge the diff under review.
- **Behavioural**: wrong output, crash, broken build, valid input rejected, or invalid input accepted.
- **Blocking**: a reproduced problem this diff must not ship with. Any one of:
  1. **Caused by the diff**: it fails on the diff but not the same way on `<BASE>` (new, or worse than before).
  2. **Part of the task**: it is in the bug or feature the task or plan sets out to fix or build, even if `<BASE>` fails too. Another path to the same bug, or a case the feature misses, counts.
  3. **Release problem**: a **People docs** (conventions-core) violation or false claim in changed docs; a breaking change without a `**Breaking:**` changelog entry and a documented remedy; a test invariant the code still has that no test covers any more; or a **Gate change**.
- **Follow-up**: a reproduced **Behavioural** defect that is not **Blocking**: it fails the same way on `<BASE>` and lies outside the task. It goes to `plans/follow-ups.md`, not into this diff.
- **Nit**: anything else worth saying that is not **Behavioural** (naming, comments, dead code, style, wording). It stays in the PR body.
- **Not a defect**: a repro whose input the language, spec, or reference tool itself rejects (e.g. a program the reference compiler refuses). Never reported as a finding.
- **Your call**: a **Blocking** item the user may accept instead of fixing, tagged in the finding: `(your call: plan design: <quote from the plan>)` when the plan prescribes the behaviour, or `(your call: gate change: <file>: <what it stops checking>)` for a **Gate change**.
- **Clean tree**: `git status --porcelain` prints nothing. Dirty → stop and list the paths; never stash, discard, or commit them.
- **Gate change**: a change that makes a gate check less: lint or format rules and excludes, quality baselines (e.g. a re-saved `sentrux gate`), coverage or size thresholds, hook or CI config, and skipped or disabled checks.
- **Base checkout**: to run anything on `<BASE>` (or another revision), `"{{BS_CLI}}" worktree add "<BASE>" base` prints a detached checkout dir; install deps there per **Dependencies** if needed, then `"{{BS_CLI}}" worktree remove <dir>`. Never check another revision out into the working tree.

## Worker rules
For every role brief (`Implementer`, `Defect Fixer`, `Code Reviewer (Pass 1)`, `Code Reviewer (Pass 2)`):
- Never spawn or dispatch subagents; probe inline.
- Put your entire reply in one final message.
- **Never end your turn while a command is still running** (gates, `bs commit`, tests, installs, probes): T3 Code treats turn-end as completion and drops your final reply. Never wait via `t3_background_wait` or a later notification; if your tool backgrounds a command, stay in-turn until it exits.
- **Writers** (`Implementer`, `Defect Fixer`):
  - **Start check**: HEAD is `$WORKING_BRANCH` and the tree is a **Clean tree** (unless your prompt sets `WIP_TAKEOVER: true`), else stop and report. Install dependencies per **Dependencies** if needed.
  - Never push, amend, or rebase; the orchestrator pushes after verifying.
  - Never edit `plans/follow-ups.md`: defects in other mechanisms go under `### Side Sightings` (**Side sightings**).
- **Reviewers** (`Code Reviewer (Pass 1)`, `Code Reviewer (Pass 2)`): never modify tracked or pre-existing dirty files, never commit, and never run the full **Test** command (the orchestrator's **Verify** (dispatch) and CI gate it).

## Target
1. **`TARGET_REPO`**:
   - In a git repo: `git rev-parse --show-toplevel`.
   - In an umbrella workspace (e.g. `~/dev/`): resolve it from the prompt (`in <repo>: ...`), the active editor tab, or an immediate subdirectory with `.git` and `AGENTS.md`.
   - Ambiguous → ask.
   - All commands and edits MUST run in `$TARGET_REPO`.
2. **Project invariants**: read `$TARGET_REPO/AGENTS.md` (Part 2) for stack, boundaries, and **Commands** (test, lint, format, build, and pre-commit gate).
   - No commands listed: `lefthook run pre-commit --all-files` if `lefthook.yml` exists, else ask.
3. **Worktrees**: a checkout failing with `already used by worktree at <path>` → stop and tell the user to continue there or free the branch (switch that worktree, or `git worktree remove <path>`). Never force it or use `--ignore-other-worktrees`.
4. **Dependencies**: a fresh checkout (a worktree or **Base checkout**) may lack installed deps (`<tool>: not found`).
   - Lockfile present but nothing installed (e.g. no `node_modules/`) → run the locked install (`AGENTS.md` **Commands**, else e.g. `npm ci`) before the first commit, gate, or probe.
   - Tool-managed binaries a gate needs (e.g. Playwright browsers) → install them with the project's documented command. None documented → report it in your gate line (**Gate runs** (conventions-writer)); never skip the command silently.
   - Never add or upgrade deps.

## Helpers
- `"{{BS_CLI}}"` (also `bs` on `PATH`) drives the workflow (`next`), renders worker prompts (`prompt`), and does every mechanical git, plan, PR, and review step (`bs` alone lists them; `--json` for structured output). Never redo its work by hand or work around it.
- **On a non-zero exit** it prints `next: <action>` as its last stderr line (`gate run` passes through the wrapped command's exit code). Do exactly that action. Commands that decide something (`next`, `review ci`) print `next:` on stdout.

## User prompts
When an interactive skill or orchestrator asks the user to choose among options (`ACTION=ask_user`, a `your call` item, dirty-tree recovery, or a plan/follow-up decision), print any needed context first, then call the host's structured user-input tool (`AskUserQuestion`, `request_user_input`, `ask_question`, `ask_user`, etc.) when available so the UI shows clickable choices and triggers a notification. Fall back to plain text only if the host has no such tool. Never call interactive prompts from a dispatched worker thread.

## Probes
- **Location**: the host's scratch dir, or, when a probe needs repo-relative imports, the dir `"{{BS_CLI}}" tree probes` prints (`.probes/`, hidden from git but not from linters). Never in source or test dirs.
- **Cleanup**: delete `.probes/` before any format or lint run, any commit, and returning (`bs gate run` and `bs commit` refuse while it exists).
- **Keeping one**: a probe worth keeping becomes a real test in the task's `Test:` file.

## People docs
Follow **Audiences** (AGENTS.md), **Changelog** (AGENTS.md), and **Docs** (AGENTS.md). In addition:
1. **Start the `CHANGELOG.md` entry** from the plan's **Release note:** header line when it has one. Otherwise write it from the user's perspective before rereading the commits or the plan.
2. **One `## [Unreleased]` entry per plan**:
   - Once a task changes user-facing behaviour (or on the final task), rewrite that entry in place to say what works as of this task. Never claim something is documented or works on targets a later task handles, and never add a bullet for fixing a regression this unreleased work introduced.
   - Purely internal tasks skip `CHANGELOG.md` until a user-facing task lands.
   - Split it only for a separate user-facing feature or a `**Breaking:**` entry under `### Changed` (needed when programs or builds that used to work now fail).
3. **Update `README.md` and `docs/`** when behaviour changed; in a plan, in the task that changes the behaviour.

## Follow-ups
**Same root, same fix**: **Scope** (AGENTS.md), where a mechanism the current diff changes counts as the one being fixed.

**What goes in the ledger**: every **Follow-up** (conventions-core), never fixed in this diff per **Scope** (AGENTS.md). **Nit** items stay in the PR body; **Not a defect** goes nowhere.

**How to record**:
- Write each one as `**<Area>:** <defect in one sentence>. Repro: `<snippet or command>` → got `<actual>`, want `<expected>`.`
- Reviewers list them under `### Follow-up`; the orchestrator runs `"{{BS_CLI}}" review followups <branch> <reply.md>...`, which appends them to `$TARGET_REPO/plans/follow-ups.md` with the branch as provenance.
- By hand (standalone `/bs-task`): append `- <entry> (<branch>, <plan-slug Task N | standalone>)` to that file (create it with `# Follow-ups` if missing).
- An entry ending ` — deferred (…): <reason>` was deferred by the user in `/bs-plan follow-ups`; leave it as is.

**Side sightings** (defects you notice while working):
1. **Blocking** for your **Writer diff**: not a sighting but your task (**Same root, same fix**). Only a probe showing it fails the same way on `<BASE>` and lies outside your task makes it item 2.
   - Probe it, and fix it if it reproduces.
   - Never return it as a guess, "not probed", "rare edge", or "path I didn't change", and never defer it.
   - **Before your final gate**, check every suspected defect you would report under `### Side Sightings` or `### Unconfirmed`, or that is behind a `### Deviations` entry, against **Blocking**.
2. **Any other defect**: isolate a one-line repro with `/bs-probe` before returning (at most two quick probes; do not debug or fix it).
   - Standalone `/bs-task`: record confirmed ones in the ledger above.
   - Dispatched writers: list them under `### Side Sightings` in your reply (repro + mechanism) for the review to classify.
3. **Two probes fail to isolate it** (item 2 only): do not drop or paraphrase it. List the exact code and command that triggered it under `### Unconfirmed`. That section holds only such defects: plan departures go under `### Deviations`, gate commands you could not run in your gate line (**Gate runs** (conventions-writer)).
