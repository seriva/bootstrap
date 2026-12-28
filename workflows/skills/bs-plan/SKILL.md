---
name: bs-plan
description: Conducts an empirical codebase audit with probe verification, defines scope boundaries, and drafts an exhaustive engineering design plan matching the bootstrap standard. `review` mode audits and tightens an existing plan against the codebase; `follow-ups` mode re-probes the open review follow-ups, groups them by root cause, and schedules the clusters the user picks as fix tasks.
---

# Autonomous Design Plan Generator (bs-plan)

Invoking `/bs-plan` authorizes inspecting code, running non-destructive probes and tests, writing a plan under `plans/`, and linking it in `plans/roadmap.md`.
- Core conventions live in `{{BS_CONVENTIONS_CORE}}`. `"{{BS_CLI}}" plan state <plan>` prints `open <task-id> <checked>/<total>`, `finishing <total>/<total>`, or `closed` (never append tasks to a `closed` plan).

## Must not break
1. **Probe before claiming.** Every gap, baseline, and code claim in a plan is backed by a recorded probe or a read of the code.
2. **Name the root, fix it once.** Every gap names its root cause, its sibling paths are probed, and one shared fix covers them.
3. **Never review your own plan.** `review` mode only runs on a plan not drafted or revised in this session; otherwise tell the user to run it in a fresh session or another model/tool.
4. **The user decides follow-ups.** Never schedule, defer, or drop a follow-up entry without their answer (**Blockers** (AGENTS.md)).

## Operational Workflow

### Step 1: Target Discovery & Context
1. Resolve `$TARGET_REPO` and read `AGENTS.md` per **Target** (conventions-core).
2. Read `$TARGET_REPO/plans/roadmap.md` (target milestone) and `plans/template.md`: its sections, order, and bracketed guidance are the plan's format rules.

### Step 2: Empirical Audit & Probing (NO ASSUMPTIONS)
1. **Codebase Inspection**: locate the exact files, modules, types, and test runners.
2. **Empirical Probes (`/bs-probe`)**:
   - Prove every claimed gap or bottleneck: run non-destructive probes per `/bs-probe` (`{{BS_PROBE_SKILL}}`) and **Probes** (conventions-core), or inspect compiler/runtime outputs.
   - Record each probe's command and observed result in `Verified Gaps & Baseline Audit`, so the evidence survives cleanup.
3. **Root Causes & Sibling Paths**:
   - Name the root cause of every gap by reading the code that produces it, not by restating the repro.
   - For each root, list every other path through the same mechanism (callers, input forms, contexts, targets, data kinds) and probe each one per `/bs-probe`. Failing paths become gaps; passing ones are controls.
   - Several paths make the same decision separately → the plan fixes that decision once in a shared mechanism instead of patching each path, so siblings are fixed by construction rather than found in review.

### Step 3: Scope Boundaries & Done Contract
1. **Scope Boundary Matrix** per the template. `In scope` rows name mechanisms so a sibling found later is in scope by rule.
2. **"Done means"**: 3–5 falsifiable exit criteria, each naming the test file, fixture, or command that proves it.

### Step 4: Draft the Design Plan
1. **Location**:
   - Versioned: `$TARGET_REPO/plans/vX.Y.Z/<plan-slug>-plan.md`.
   - Continuous: `$TARGET_REPO/plans/<plan-slug>-plan.md`.
2. **Implementation Tasks (The Task Contract)**:
   - **1 Task = 1 `/bs-run local` Run**: 1 fresh implementer worker, 1 atomic commit, and 1 focused 2-pass local review on `feat/<plan-slug>`. All tasks land together in 1 final PR with 1 Full gate and CI run at plan end.
   - **Flat task list**: write `- [ ] Task 1: ...`, `- [ ] Task 2: ...` in execution order under `## Implementation Tasks` (optional `### <Group>` headings are purely cosmetic for readability).
   - **Scope & size**:
     - **1 concern per task**: never mix API design with unrelated roots; exact paths in `Files:` (no lazy globs).
     - **Size by complexity & tier**: *new logic* (`low` tier): **1–3 source files** (+tests), **~100–200 net logic LOC** (`high` tier: 3–6 files / ~300–400 LOC). *Mechanical transforms or pure data* (param threading, oracle-verified migrations, static tables, test retirement): **1 cohesive module/layer**—no arbitrary mid-file splits or multi-PR churn; for `low` tier, cap at **≤6 symbols** and **~50 hand edits** (above ~50 sites, use a transform script + fixture check or symbol/function-group splits).
     - **Plan size**: 5–12 tasks (hard max 15); split larger efforts into sequential plans via `**Related:**` and `plans/roadmap.md`.
     - **Cross-cutting refactors**: **Add → Shim/Dual-write → Migrate (per module/layer) → Drop** when one commit breaks tests or grows unreviewable; otherwise keep breaking changes atomic with their migrations.
     - Fold user-facing doc updates into the behaviour-changing task.
   - **Ordering**: put prerequisite work first so later tasks never rewrite earlier test assertions.
   - **Self-contained tasks**: `Files:` / `Spec:` / `Test:` / `Done when:`, 1 atomic commit passing `Test:` and commit hook. Put exact signatures, data shapes, **symbol/function anchors** (rules + tricky exceptions, not brittle line-number dumps), **before → after grep count checks**, **1 before/after snippet** per pattern, **old → new signature tables** for param threading, **pseudocode** for tricky logic/concurrency, edge cases, and non-goals in `Spec:`.
   - **No gate-only work**: no test-only, lint-only, or changelog-only tasks (`/bs-run exec` does those).

### Step 5: Link Roadmap & Summary
1. Link the new plan in `$TARGET_REPO/plans/roadmap.md`: under `## [vX.Y.Z]` (versioned) or `## Upcoming` (continuous).
2. Present a concise summary: plan link, probe findings, scope boundaries.
3. **Hand-off**: suggest `/bs-plan review` in a fresh session, then committing the changed plan files (here `docs(<plan-slug>): add design plan`, with `plans/roadmap.md`) before `/bs-run exec`, which needs a clean tree.

---

## Review Mode (`/bs-plan review [<plan-path>]`)

Audits and tightens an existing plan against `$TARGET_REPO` (Must-not-break rule 3).

1. **Target & Plan**:
   - Run Step 1.
   - `$PLAN_FILE`: `<plan-path>`, else the one plan `"{{BS_CLI}}" plan state active` lists (it lists several → ask).
   - **Plan branch check**: `feat/<plan-slug>` exists locally or on origin → the plan is in progress there and other copies are stale. Check it out and `git pull --ff-only` before reading or editing the plan (tree dirty → ask).
2. **Empirical Plan Audit**: audit `$PLAN_FILE` against `$TARGET_REPO` with read-only probes per **Probes** (conventions-core):
   - **Codebase accuracy (Step 2)**:
     - Every claim about existing code (files, symbols, types, callers, baselines) in `Verified Gaps`, `Approach`, and `Implementation Tasks` holds in `$TARGET_REPO`.
     - Proposed new files and symbols are checked for feasibility and consistency, not existence.
   - **Scope & coverage (Step 3)**:
     - Every `Verified Gaps` row maps to a `Task <id>`, or to an `Excluded` row with a reason.
     - Completing all tasks satisfies every `"Done means"` item.
   - **Root causes (Step 2.3)**:
     - Every gap names a root confirmed in the code.
     - The sibling paths of each root are probed (spot-check a few unlisted ones).
     - No root is fixed by separate per-path tasks where one shared fix would cover them.
   - **Execution readiness (Step 4)**:
     - Tasks compile and pass tests sequentially without forward dependencies and obey **Changelog** (AGENTS.md) / **Docs** (AGENTS.md).
     - **Executability & sizing (Step 4.2)**: flag lazy `Files:` globs, mixed API design + unrelated migration, bundled roots, oversized logic tasks, over-fragmented mechanical tasks (arbitrary mid-file splits or multi-PR churn), unscripted >50-site or >6-symbol `low`-tier tasks, brittle line-number dumps, or missing signatures / count checks / signature tables / pseudocode / `Test:` assertions. Past 15 tasks → propose sequential plans per **Blockers** (AGENTS.md).
   - **In-scope edge cases**: check touched callers, types, and `AGENTS.md` boundaries for missed interactions or broken invariants, without proposing features outside the `Scope Boundary Matrix`.
3. **Revise & Summarize**:
   - Scope or design trade-off → ask the user per **Blockers** (AGENTS.md).
   - Otherwise fix verified issues in `$PLAN_FILE` in place.
   - Report findings, probes run, and edits made (or `PLAN_LGTM`), then the Step 5 **Hand-off** (commit only).

---

## Follow-up Mode (`/bs-plan follow-ups [<plan-path>]`)

Run by the user to turn open entries in `plans/follow-ups.md` (**Follow-ups** (conventions-core)) into planned work (Must-not-break rule 4).
- **Which entries**:
  - With `<plan-path>` (must not be `closed` per `plan state`): entries whose provenance names its `<plan-slug>`, plus open entries its Scope Rule covers.
  - Without: every open entry.
  - Deferred entries: only if the user asks.

1. **Context**:
   - Step 1 above, plus the Scope Rule & Boundary Matrix of every active plan (`"{{BS_CLI}}" plan state active`).
   - With `<plan-path>`: run the **Plan branch check** (Review Mode Step 1) for it now.
2. **Re-probe every entry** per **Probes** (conventions-core):
   - Entries that no longer reproduce, or are already scheduled in an active plan → propose them for deletion.
   - Name each entry's root cause by reading the code (Step 2.3), then cluster the entries by root.
3. **Widen each root** per Step 2.3: probe the root's other paths, not only the logged repros.
4. **Ask the user** (per **User prompts** (conventions-core)):
   - Present each cluster: root, entries, failing siblings, rough size per Step 4.2.
   - Recommend a target: `<plan-path>`, another active plan whose Scope Rule covers it, or a new `follow-ups-YYYY-MM-DD` plan.
   - Per cluster the user picks **Schedule** (and where), **Defer** (with their reason), or **Drop**.
   - Write nothing until they answer.
5. **Schedule**:
   - Before editing an existing target plan, run the **Plan branch check** (Review Mode Step 1) for it.
   - Targets on different plan branches are scheduled and committed one branch at a time.
   - In each target plan:
     - Add `### Review follow-ups (YYYY-MM-DD)` to Verified Gaps, grouped by root (`Area | Finding | Evidence & probe`: repro, observed vs expected, originating PR, siblings and passing controls).
     - Append fix tasks per cluster with the next task numbers (split by Step 4.2 sizing; never merge unrelated roots). Each task fixes the shared mechanism, with each repro and sibling as a `Test:` assertion.
     - Note under the first new task that it was scheduled from review follow-ups.
   - A new plan is drafted with Steps 1–5.
6. **Update the ledger**:
   - Delete scheduled, dropped, and no-longer-reproducing entries.
   - Append ` — deferred (<plan-slug or user>): <reason>` to deferred ones.
7. **Summary**:
   - Report the re-probes, each cluster's decision, new tasks or plans, and deferrals.
   - Step 5 **Hand-off**, with `docs(<plan-slug>): schedule review follow-ups` (on `feat/<plan-slug>` when extending a plan).
