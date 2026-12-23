# Changelog

All notable changes to this project will be documented here.

Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/)
Versioning: continuous (rolling `[Unreleased]`, calendar sections `[YYYY-MM]` when a milestone is cut)

## [Unreleased]

### Added
- **Workflow skills & unified `bs` CLI (`./install.sh`)**: Installs `/bs-plan`, `/bs-run` (`exec`, `pr`, `local`, plus per-repo schemas), `/bs-task`, `/bs-review`, and `/bs-probe` across Antigravity, Claude Code, Codex, and Pi, backed by the `bs` state-machine CLI. Upgrade later from the same checkout with `bs install`; see [README.md](README.md) for usage.
- **Two-tier model and effort routing & end-of-plan final review**: Configure default (`BS_IMPLEMENTER`, `BS_REVIEWER`) and optional high-tier (`BS_IMPLEMENTER_HIGH`, `BS_REVIEWER_HIGH`) routes as `<provider>[:<model>][@<effort>]` in `~/.bootstrap/models.env` (read on every run) or override per run with `--tier low|high`, `--implementer`, and `--reviewer`, with Pi supported as a provider. When `BS_REVIEWER_HIGH` is set, `/bs-run exec` on the default `low` tier runs one holistic high-tier review cycle over the full plan diff before opening the final PR; run `bs models --host <provider>` to inspect resolved routes and warnings, and see [README.md](README.md#choosing-models).
- **Follow-up bug ledger & triage (`/bs-plan follow-ups`)**: Out-of-scope bugs found in review are recorded with repros in `plans/follow-ups.md` instead of expanding the diff. Run `/bs-plan follow-ups` to re-probe logged bugs, group them by root cause, and schedule, defer, or drop each group.
- **Project scaffolding (`bs init`) & rule sync (`bs sync`)**: Initialize repositories with shared agent rules, pre-commit gates, CI, and a planning workspace (`bs init <dir> --type continuous|versioned`). Run `bs sync` (or `bs sync --check`) to keep shared rules aligned across sibling repos without overwriting project-specific settings.
- **Turnkey Docker agent server**: Combines T3 Code, web VS Code (`code-server`), and configurable worker CLIs (`ENABLED_WORKERS` in `docker/.env`) with bootstrap pre-installed. See [README.md](README.md#docker-agent-server-docker) for setup.

### Changed
- **Breaking:** Orchestrated workflows now run via `/bs-run` (`exec`, `pr`, `local`) through T3 Code child threads instead of native subagents or retired skills (`/bs-loop`, `/bs-exec`, `loop`, `local-loop`, `/design-plan`, `/execute-plan`, `/dev-loop`). Rename any `.bootstrap/flows/loop/` or `local-loop/` overrides to `pr/` and `local/`, re-run `./install.sh` (not an older `bs install`), and remove any leftover legacy skill folders; standalone `/bs-plan`, `/bs-task`, `/bs-review`, and `/bs-probe` still run inline outside T3 Code.
- **Breaking:** `/bs-run exec` now runs plans task by task on `feat/<plan-slug>` via `/bs-run local` and opens a single final PR instead of one PR per phase (`--auto` is removed and `--phase` is now `--task-id`). Merge or close any open phase PRs first, then re-run `bs install` and `bs sync`.
- **Breaking:** `--pairing`, `--implementer-model`, `--reviewer-model`, per-provider default models, and automatic fix escalation are removed. Name each role's route in `BS_IMPLEMENTER`, `BS_REVIEWER`, `BS_IMPLEMENTER_HIGH`, and `BS_REVIEWER_HIGH` (or `--tier` / `--implementer` / `--reviewer`), check for stale keys with `bs models`, and upgrade with `./install.sh`.
- **Breaking:** `--fixer` and `BS_FIXER` are removed; defect fixes now always run on the active tier's implementer at `high` effort. Remove `BS_FIXER` from `~/.bootstrap/models.env`, drop `--fixer` from CLI invocations, and use `--tier high` (or `BS_IMPLEMENTER_HIGH` / `BS_REVIEWER_HIGH`) for higher-tier runs.
- **Breaking:** Bootstrap now stores its installed CLI, `models.env`, and `state/` together under `${BS_HOME:-~/.bootstrap}` instead of separate XDG directories (`~/.local/share/bootstrap`, `~/.config/bootstrap`, `~/.local/state/bootstrap`). Move any existing `models.env` to `~/.bootstrap/models.env`, update Docker volume mounts to `/home/coder/.bootstrap`, and re-run `./install.sh`.
- **Breaking:** Reviews now sort findings into `Blocking`, `Follow-up`, and `Nit` instead of `High`, `Medium`, `Low`, and `Out of Scope`. Re-run `./install.sh` and restart any mid-pass review (state already saved in open PRs keeps working).
- **Breaking:** The Docker container no longer starts `code-server` without authentication. Set `PASSWORD` (or `HASHED_PASSWORD`) in `docker/.env`, or set `CODE_SERVER_AUTH=none` explicitly.
- **Safer orchestration, interactive prompts & WIP recovery**: Orchestrated workflows never implement task code inline and prompt via your tool's interactive question UI (including a bundled `ask_user` Pi extension in the Docker container) on dirty trees, `(your call: …)` review items, and follow-up triage. Interrupted-worker edits can be handed to a fresh worker with `--fact resume_wip=true` (`implementer` or `fixer` when commits exist), discarded, or left untouched; ad-hoc `/bs-task` and `/bs-review` still work alongside uncommitted edits.
- **Faster task gates & stricter verification**: Plan tasks run the Task gate (format, lint, and task tests) while the Full gate runs once before the final PR, docs-only review fixes run format and lint only, and partial or skipped runs no longer count as passing.
- **Leaner worker context & human-readable docs**: Workers load short role-specific briefs while user-facing docs, changelogs, commits, and PR descriptions (built with `bs pr body` / `--final`) stay in plain prose, and completed continuous plans are archived automatically.

### Fixed
- **Worktree compatibility**: Workflows work reliably from git worktrees (including T3 Code threads) without diffing stale base branches, breaking on branches checked out elsewhere, or leaking throwaway probes.
- **PR CI, merge & final-PR reliability**: All-skipped CI checks and merge conflicts are reported accurately, green CI no longer marks a `BLOCKED_BY_DEFECTS` PR ready, and `/bs-run exec` merges base-branch updates before opening and reporting the final PR.
- **Review accuracy & schema validation**: Reviews verify rewritten tests preserve invariants, catch partial fixes and fix regressions, ignore input rejected by the language itself, and scope user-granted extra reviews to the new fix; `bs schema --validate` rejects unreachable workflow steps.
- **Sync, installer & Docker stability**: `bs sync` leaves non-bootstrap repos untouched, `bs install` cleans up removed skills and helpers, Claude Code settings and bootstrap review/gate checkpoints persist across container rebuilds, unknown `ENABLED_WORKERS` fail the build, and T3 Code logs stay capped.
- **Checkpoint recovery & legacy phase PRs**: `bs verify mark-reviewed --head <rev>` can record a committed review checkpoint while next-task WIP is in the tree, and `/bs-run exec` advances past already-merged legacy phase PRs when no local checkpoint exists yet.

<!-- Add changes here as you work. When cutting a milestone, move this block to a calendar section:
## [YYYY-MM]
### Added / Changed / Fixed / Removed
- ...
-->
