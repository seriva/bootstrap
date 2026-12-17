# Agentic Development Bootstrap Agent Guide

# Part 1: Agent Workflow
> [!IMPORTANT]
> **IMMUTABLE SECTION:** Do not modify Part 1 unless explicitly instructed. This is a universal standard. Only adjust Part 2 (Project Context) for project-specific needs.

## 1. Context & Rules
- **Caveman Speak:** Progress updates and tool-call narration use "caveman" style (extreme density, zero fluff, drop grammar, `->` for correlations). Explanations and answers to the user use normal readable prose.
- **Audiences:** Every file has one reader. *People* read `README.md`, `docs/`, `CHANGELOG.md`, commit bodies, and PR summaries: plain prose, no task/phase/follow-up IDs, no references to plans. *Agents* read `plans/` (plans, `roadmap.md`, `follow-ups.md`): dense, symbol-heavy, ID-heavy text is fine there.
- **Skills Override:** While running a skill (`/bs-plan`, `/bs-run`, `/bs-task`, `/bs-review`, `/bs-probe`), its rules override **Audiences**, **Blockers**, **Quality**, **Branches**, and **Commits & PR Titles** here.
- **Plan-first:** Non-trivial features (multi-component, arch-altering, risky) require a design plan created with `/bs-plan` and tracked in `plans/roadmap.md`. Active plans live under `plans/` (or milestone subfolders like `plans/vX.Y.Z/`); check off tasks (`- [x]`) as they land.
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

Canonical headquarters for agentic development standards, project scaffolding (`scaffold/`), and multi-vendor autonomous AI skills (`workflows/`), driven by the `bs` CLI (`cli/`). Synchronizes workflow rules across sibling repositories via `bs sync` and deploys global agent skills via `bs install` (`./install.sh` for the first install).

## Tech Stack

- **Language / Runtime**: Python 3 (`cli/`, tests), Bash (`set -euo pipefail`; `install.sh`, `docker/`), Markdown (`SKILL.md`, templates)
- **Verification / Quality Gates**: `./tests/lint.sh` (`bash -n`, ShellCheck, and Python syntax checks) and `./tests/run.py` (every `tests/test_*.py` module, in parallel)

## Commands

- **Test**: `./tests/run.py` (one module: `./tests/run.py test_install`, or `python3 -m unittest tests.test_install`); tests run `bs` against throwaway git repos, a sandboxed `$HOME`, and a fake `gh`
- **Lint**: `./tests/lint.sh` (runs `bash -n`, ShellCheck — needs `shellcheck` on `PATH` — and Python syntax checks across every shell and Python script in the repo)
- **Format**: none
- **Build**: none (deploy skills with `bs install`, sync sibling repos with `bs sync`)
- **Pre-commit gate**: `./tests/lint.sh && ./tests/run.py`

## Architecture

- `scaffold/` — Pristine starter templates copied into new repositories by `bs init` (`AGENTS.md`, `CLAUDE.md`, `.github/`, `lefthook.yml` + shared `lefthook-bootstrap.yml`, `plans/`, plus `CHANGELOG.md` and `plans/roadmap.md` from `templates/<profile>/`). `scaffold/AGENTS.md` Part 1 is the canonical source of truth.
- `cli/` — Zero-dependency Python 3 `bs` CLI (`bs` launcher + `bs_cli/` package) installed to `${XDG_DATA_HOME:-~/.local/share}/bootstrap/cli/` (and symlinked at `~/.local/bin/bs`), referenced in docs via `{{BS_CLI}}`. Evaluates `workflows/flows/*/workflow.json` (`next`, `schema`, supporting `--schema` and `--fact key=value`), renders fresh-context worker prompts (`prompt`, supporting custom roles and `--var key=value`), runs mechanical helpers (`tree`, `branch`, `commit`, `worktree`, `diff`, `verify`, `gate`, `role`, `models`, `plan`, `pr`, `review`), and manages installs and repos (`install`, `init`, `sync`), storing pre-PR verification checkpoints out-of-repo under `${XDG_STATE_HOME:-~/.local/state}/bootstrap/runs/`. Supports `--json` and enforces `next: <action>` on non-zero exits without tracebacks. Modules map to domains: `engine` (state-machine evaluation), `facts` (one collector per `"facts"` capability), `schema`, `prompts`, `roles`, `git_ops` (tree/branch/commit/worktree/diff), `verify` (post-worker commit and gate checks), `gate`, `state_cache`, `plan`, `pr` (CI wait), `pr_body`, `review` (reply parsing), `review_state` (Gate line, report, and state block in the PR body), `install`, `scaffold`.
- `workflows/` — Content the `bs` engine runs, deployed machine-wide by `bs install`. Skills contain `{{BS_*}}` placeholders that only `bs install` renders, so they are not usable straight from the repo.
  - `workflows/skills/` — Global autonomous workflows (`bs-plan`, `bs-run`, `bs-task`, `bs-review`, `bs-probe`).
  - `workflows/flows/` — Co-located workflow folders (`exec/`, `loop/`, `local-loop/`, `review/`, plus `workflow.schema.json`), each pairing `workflow.json` (composable `"facts"` capabilities `none|git|pr|plan|diff`, optional `"verify"`, and `"rules_ref"`/`"rules"`) with readable `rules.md` sections (`rules.md#<section>`). Per-repo overrides and custom flows resolve from `.bootstrap/flows/<name>/workflow.json`.
  - `workflows/roles/` — One short brief per built-in worker role (`role-implementer.md`, `role-defect-fixer.md`, `role-reviewer.md`, `role-verifier.md`), mirrored per repo by `.bootstrap/roles/role-<name>.md`. Workers load their brief plus only the shared convention docs they need (`conventions-core.md`, plus `conventions-writer.md` for writers), referenced via `{{BS_<NAME_UPPER>}}` (`role-implementer.md` → `{{BS_ROLE_IMPLEMENTER}}`).
  - `workflows/shared/` — Shared convention docs (`conventions-core.md`, `conventions-writer.md`, `dispatch.md`) installed to `${XDG_DATA_HOME:-~/.local/share}/bootstrap/` with placeholders rendered. Models are not installed: `bs role resolve`/`bs next` read the user's `${XDG_CONFIG_HOME:-~/.config}/bootstrap/models.env` (`BS_IMPLEMENTER`, `BS_REVIEWER`, `BS_FIXER`, each `<provider>[:<model>][@<effort>]`) on every run; flags `--implementer`/`--reviewer`/`--fixer` win, an unset role runs on the host, an unset fixer on the implementer's provider and model; a route without `@<effort>` runs at high effort. `bs models` shows settings, routes, and warnings.
- `install.sh` — First-time installer: runs `cli/bs install` from this checkout. `bs install` (`bs_cli/install.py`) detects Antigravity, Claude Code, Codex, and Pi, installs the CLI, flows, roles, shared docs, and `scaffold/` under `${XDG_DATA_HOME:-~/.local/share}/bootstrap/`, writes `cli/paths.json` (recording this repo as `source`, so a later `bs install` re-installs from it), links `~/.local/bin/bs`, renders placeholders, and removes stale docs, CLI modules, roles, flows, and `bs-*` skill entries while keeping the user's own files.
- `docker/` — Agent container: T3 Code + code-server image with worker harnesses (`harness-install`), pairing helper (`t3-pair`), `entrypoint.sh`, `upgrade.sh` (in-place), `rebuild.sh` (cacheless). Build context is the repo root, filtered by `.dockerignore`.
- `bs init` / `bs sync` (`bs_cli/scaffold.py`) — `init` copies the installed scaffold into a new repo for a profile (`--type continuous|versioned`). `sync` propagates `scaffold/AGENTS.md` Part 1, `CLAUDE.md`, `plans/template.md`, `lefthook-bootstrap.yml` (and checks `lefthook.yml` extends it), and the bootstrap-managed `.gitignore` block to the named repos, else to the current directory if it has an `AGENTS.md`, else to each direct subdirectory that has one. The bootstrap checkout (recognized by `scaffold/` + `cli/bs_cli/`) only gets its own `AGENTS.md` Part 1 synced. A target whose `AGENTS.md` has no Part 1 is reported as drift and otherwise left untouched.
- `tests/` — Python `unittest` modules sharing `support.py` (sandboxed repos, a `bs` runner that fails the test if a helper changed the work tree, one file-driven fake `gh`). `test_git_helpers` (`tree`, `commit`, `worktree`, `diff`, `verify`, `gate`), `test_plan_helpers`, `test_review_helpers` (`review *`, `pr ci`), `test_roles_and_contract` (`role resolve`, per-role model settings, `bs models`, and the rule that every non-zero exit ends in a `next:` line with no traceback), `test_cli` (schema, `next` end-to-end replays, prompts), `test_scaffold` (`init`/`sync`), and `test_install` (install into a sandboxed `$HOME`, rendered placeholders and paths, every `bs` command the docs cite exists, tagged doc references resolve, word budget). `run.py` runs the modules in parallel.
- `tests/lint.sh` — Runs `bash -n`, ShellCheck (warnings and errors) on every shell script, and Python syntax checks on every Python script in the repo, discovered by shebang or `.py` extension so extensionless helpers are included.
- `.github/workflows/ci.yml` — CI for this repo: `tests/lint.sh` and `tests/run.py` on every PR and push to `main`.
- `README.md` — Human-facing guide: quick start, how the `bs-*` skills fit together, sync, supported tools, repository layout.

