# Agentic Development Bootstrap Agent Guide

# Part 1: Agent Workflow
> [!IMPORTANT]
> **IMMUTABLE SECTION:** Do not modify Part 1 unless explicitly instructed. This is a universal standard. Only adjust Part 2 (Project Context) for project-specific needs.

## 1. Context & Rules
- **Caveman Speak:** Progress updates and tool-call narration use "caveman" style (extreme density, zero fluff, drop grammar, `->` for correlations). Explanations and answers to the user use normal readable prose.
- **Audiences:** Every file has one reader. *People* read `README.md`, `docs/`, `CHANGELOG.md`, commit bodies, and PR summaries: plain prose, no task/phase/follow-up IDs, no references to plans. *Agents* read `plans/` (plans, `roadmap.md`, `follow-ups.md`): dense, symbol-heavy, ID-heavy text is fine there.
- **Skills Override:** While running a skill (`/bs-plan`, `/bs-run`, `/bs-task`, `/bs-review`, `/bs-probe`), its rules override **Audiences**, **Blockers**, **Quality**, **Branches**, and **Commits & PR Titles** here.
- **Plan-first:** Non-trivial features (multi-component, arch-altering, risky) require a design plan created with `/bs-plan` and tracked in `plans/roadmap.md`. Active plans live under `plans/` (or milestone subfolders like `plans/vX.Y.Z/`); on completion `/bs-run exec` moves continuous plans to `plans/archive/`, while versioned plans stay in their milestone folder. Track execution by checking off tasks (`- [x]`) as they land.
- **TDD:** Write failing tests first for non-trivial logic (if applicable).
- **Quality:** Run format/lint before every commit. Before opening a PR, update `CHANGELOG.md` & `README.md` when user-facing behavior changed.
- **Changelog:** Write for someone upgrading, not for the reviewer: at most two plain sentences per entry saying what is different for them and why it matters. Name only the APIs or flags the reader needs to act on and link to docs for full lists. Never include task, phase, or follow-up IDs, file paths, test fixture names, or internal identifiers, and never paste the commit body. One entry per feature or plan: rewrite it as later work lands instead of appending. Breaking changes go under `### Changed`, start with **Breaking:**, and say what to do. Good: "Collision checks are about twice as fast on large maps." Bad: "Add 4-wide SIMD triangle-packet kernel in `collision/packet.go` behind `useSIMD` (Task 2.3)."
- **Docs:** `README.md` and `docs/` describe how to use the project as it is now: start from what the reader wants to do, show a short example, then the details. No change history (that is the changelog), no plan or task references, and no implementation notes outside docs that are explicitly about internals. Generated tables are fine.
- **Verify:** Run tests/compiler or ask user to visually verify before concluding/commit/PR. Never assume.
- **Blockers:** Stop and ask user on ambiguity; do not guess.
- **Scope:** Stick strictly to requested task/plan. No unrequested features/refactoring. A defect with the same root cause as the one being fixed (the same mechanism reached through another path) is part of the task: fix the mechanism once, not each path. Other real bugs go in `plans/follow-ups.md` with a one-line repro, not into the diff.
- **Dependencies:** Use existing packages/standard lib. Ask before adding new dependencies.
- **Stuck:** If same approach fails twice, stop and ask user. Do not retry blindly.
- **Code Preservation:** Do not delete existing comments, docstrings, or unrelated code unless explicitly instructed.

## 2. Git Standards
- **No Auto-Commit:** Never run `git commit`, `git push`, or history-rewriting commands unless the user explicitly asks in the current turn. Make changes, run quality gates, report, then wait for the user to commit or instruct. Exception: invoking `/bs-run` is explicit permission to branch, commit, push, and open/merge PRs exactly as that workflow schema defines, including for the subagents it spawns.
- **Branches:** Default branch is releasable; the pre-commit hook is the gate. Commit directly to it. Use a `<type>/<task-slug>` (`feat/` or `fix/`) branch + PR only when the user asks, via `/bs-run loop`, or when the change is risky enough to want CI green before merge. Multi-phase plans use epic branch `feat/<plan-slug>` and phase branches `feat/<plan-slug>-phase-<N>`.
- **Commits & PR Titles:** Conventional Commits (`<type>[(<scope>)]: <summary>`). Use a scope when it names something real: the plan slug for plan work, else a module or area; omit it rather than invent one. Subject ≤72 chars, imperative mood. Body explains *why*. One logical change per commit.
- **Artifacts:** Never commit temporary agent session files (e.g., scratchpads, tool-specific session state). Official feature plans (including task checklists) should be committed.
- **Security:** Never commit secrets/API keys. Ensure `.env` is gitignored.
- **Self-Review:** Review `git diff` before commit. Strip debug logs/stray changes.

---

# Part 2: Project Context

## Project Identity

- **Release Model**: Continuous

Canonical headquarters for agentic development standards, project scaffolding (`scaffold/`), and multi-vendor autonomous AI skills (`workflows/`). Synchronizes workflow rules across sibling repositories via `sync.sh` and deploys global agent skills via `install.sh`.

## Tech Stack

- **Language / Runtime**: Bash (`set -euo pipefail`), Python 3 (`sync.py`, `workflows/cli/`), Markdown (`SKILL.md`, templates)
- **Verification / Quality Gates**: `./tests/lint.sh` (`bash -n`, ShellCheck, and Python syntax checks), `./sync.sh --check .`, `./tests/smoke.sh`, `./tests/scripts.sh` (includes `tests/test_cli.py`)

## Commands

- **Test**: `./sync.sh --check . && ./tests/smoke.sh && ./tests/scripts.sh` (smoke test runs `init.sh`, `sync.sh`, and `install.sh` against throwaway targets in a temp dir; script tests run the helper scripts against throwaway git repos)
- **Lint**: `./tests/lint.sh` (runs `bash -n`, ShellCheck — needs `shellcheck` on `PATH` — and Python syntax checks across every shell and Python script in the repo)
- **Format**: none
- **Build**: none (deploy skills with `./install.sh`, sync sibling repos with `./sync.sh`)
- **Pre-commit gate**: `./tests/lint.sh && ./sync.sh --check . && ./tests/smoke.sh && ./tests/scripts.sh`

## Architecture

- `scaffold/` — Pristine starter templates copied into new repositories by `init.sh` (`AGENTS.md`, `CLAUDE.md`, `.github/`, `lefthook.yml` + shared `lefthook-bootstrap.yml`, `plans/`, plus `CHANGELOG.md` and `plans/roadmap.md` from `templates/<profile>/`). `scaffold/AGENTS.md` Part 1 is the canonical source of truth.
- `workflows/` — Everything `install.sh` deploys machine-wide. Skills contain `{{BS_*}}` placeholders that only `install.sh` renders, so they are not usable straight from the repo.
  - `workflows/skills/` — Global autonomous workflows (`bs-plan`, `bs-run`, `bs-task`, `bs-review`, `bs-probe`).
  - `workflows/flows/` — Co-located workflow folders (`exec/`, `loop/`, `local-loop/`, `review/`, plus `workflow.schema.json`), each pairing `workflow.json` (composable `"facts"` capabilities `none|git|pr|plan|diff`, optional `"verify"`, and `"rules_ref"`/`"rules"`) with readable `rules.md` sections (`rules.md#<section>`). Per-repo overrides and custom flows resolve from `.bootstrap/flows/<name>/workflow.json`.
  - `workflows/roles/` — One short brief per built-in worker role (`role-implementer.md`, `role-defect-fixer.md`, `role-reviewer.md`, `role-verifier.md`), mirrored per repo by `.bootstrap/roles/role-<name>.md`. Workers load their brief plus only the shared convention docs they need (`conventions-core.md`, plus `conventions-writer.md` for writers), referenced via `{{BS_<NAME_UPPER>}}` (`role-implementer.md` → `{{BS_ROLE_IMPLEMENTER}}`).
  - `workflows/cli/` — Zero-dependency Python 3 `bs` CLI (`bs` launcher + `bs_cli/` package) installed to `${XDG_DATA_HOME:-~/.local/share}/bootstrap/cli/` (and symlinked at `~/.local/bin/bs`), referenced in docs via `{{BS_CLI}}`. Evaluates `workflows/flows/*/workflow.json` (`next`, `schema`, supporting `--schema` and `--fact key=value`), renders fresh-context worker prompts (`prompt`, supporting custom roles and `--var key=value`), and runs mechanical helpers (`tree`, `branch`, `commit`, `worktree`, `diff`, `verify`, `gate`, `role`, `plan`, `pr`, `review`), storing pre-PR verification checkpoints out-of-repo under `${XDG_STATE_HOME:-~/.local/state}/bootstrap/runs/`. Supports `--json` and enforces `next: <action>` on non-zero exits without tracebacks.
  - `workflows/shared/` — Shared convention docs (`conventions-core.md`, `conventions-writer.md`, `dispatch.md`) installed to `${XDG_DATA_HOME:-~/.local/share}/bootstrap/` with placeholders rendered, plus `models.env`: default paired and fix-escalation model names installed into `cli/models.env` with `${XDG_CONFIG_HOME:-~/.config}/bootstrap/models.env` overrides applied.
- `init.sh` — Scaffolding initializer for new projects with profile selection (`--type continuous|versioned`).
- `install.sh` — Conditional multi-vendor skill installer (Antigravity, Claude Code, Codex, Pi, Copilot). Installs `workflows/cli/` + `paths.json` + `~/.local/bin/bs`, renders placeholders, and removes stale docs, CLI modules, retired `scripts/`, and `bs-*`/pre-rename skill entries while keeping the user's own files.
- `docker/` — Agent container: T3 Code + code-server image with worker harnesses (`harness-install`), pairing helper (`t3-pair`), `entrypoint.sh`, `upgrade.sh` (in-place), `rebuild.sh` (cacheless). Build context is the repo root, filtered by `.dockerignore`.
- `sync.py` (invoked directly or via `sync.sh`) — Propagates `scaffold/AGENTS.md` Part 1, tool bridge files, `plans/template.md`, `lefthook-bootstrap.yml` (and checks `lefthook.yml` extends it), and the bootstrap-managed `.gitignore` block to sibling projects (and keeps root `AGENTS.md` Part 1 in sync). A target whose `AGENTS.md` has no Part 1 is reported as drift and otherwise left untouched, as is a CI workflow with a legacy `if:` that skips phase PRs.
- `tests/smoke.sh` — Smoke test: `init.sh` for both profiles, `sync.sh` drift/repair/idempotency, `--check` exit codes, leaving a repo without Part 1 untouched, `install.sh` into a sandboxed `$HOME` (no unrendered `{{BS_*}}` placeholders, `cli/bs` + `paths.json` + `models.env` overrides + `~/.local/bin/bs` symlink, `bs schema --validate`, stale entries and legacy `scripts/` removed while keeping the user's own), every tagged cross-file doc reference resolves, and the skills plus shared docs stay within the word budget.
- `tests/scripts.sh` & `tests/test_cli.py` — Unified `bs` CLI integration and unit tests against throwaway git repos and fake `gh`: `tree`, `branch create`, `commit`, `plan state|drift|branch`, `review state|get|record|set|ci|check`, `pr ci|body`, `worktree`, `diff target|cleanup`, `role resolve`, `gate run`, `verify commits|mark-gated`, `schema` (validate/JSON/Mermaid), `next` (guardrails and end-to-end replay across `exec`/`loop`/`local-loop`/`review`), `prompt` (all 5 built-in roles + custom repo-local roles), and the helper contract: every non-zero exit ends in a `next:` line with no traceback.
- `tests/lint.sh` — Runs `bash -n`, ShellCheck (warnings and errors) on every shell script, and Python syntax checks on every Python script in the repo, discovered by shebang or `.py` extension so extensionless helpers are included.
- `.github/workflows/ci.yml` — CI for this repo: `tests/lint.sh`, `tests/scripts.sh`, and `tests/smoke.sh` on every PR and push to `main`.
- `README.md` — Human-facing guide: quick start, how the `bs-*` skills fit together, sync, supported tools, repository layout.

