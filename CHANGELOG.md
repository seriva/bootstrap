# Changelog

All notable changes to this project will be documented here.

Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/)
Versioning: continuous (rolling `[Unreleased]`, calendar sections `[YYYY-MM]` when a milestone is cut)

## [Unreleased]

### Added
- **Global workflow skills (`./install.sh`)**: Installs `/bs-plan` and `/bs-run` (`exec`, `pr`, `local`, plus custom schemas) for plan-to-PR or local-only automation, alongside `/bs-task`, `/bs-review`, and `/bs-probe` for ad-hoc work, across Antigravity, Claude Code, Codex, and Pi. After pulling updates, `bs install` upgrades from the same checkout. See [README.md](README.md) for usage.
- **Models per role**: Choose the provider, model, and effort for the implementer, reviewer, and defect fixer (`BS_IMPLEMENTER`, `BS_REVIEWER`, `BS_FIXER`, written `<provider>[:<model>][@<effort>]`) in `~/.config/bootstrap/models.env`, which is read on every run, or per run with `--implementer`, `--reviewer`, and `--fixer`; Pi is a routable provider. `bs models --host <provider>` shows what each role will run; see [README.md](README.md#choosing-models).
- **Follow-up bug ledger & triage (`/bs-plan follow-ups`)**: Old bugs a review finds outside the task are recorded with repros instead of getting lost in PR comments or causing scope creep. Run `/bs-plan follow-ups` to re-probe logged bugs, group them by root cause, and schedule, defer, or drop each group.
- **Project scaffolding (`bs init`) & rule sync (`bs sync`)**: `bs init <dir> --type continuous|versioned` initializes a repository with shared agent rules, pre-commit gates, CI, and a planning workspace. `bs sync` (and `bs sync --check`) keeps shared rules, hooks, and ignore blocks aligned across sibling repositories while leaving project-specific settings untouched.
- **Turnkey Docker agent server**: Adds an isolated container combining T3 Code, web-based VS Code, and configurable worker CLIs — Pi among the workers enabled by default, change the set with `ENABLED_WORKERS` in `docker/.env` — with bootstrap skills pre-installed. See [README.md](README.md#docker-agent-server-docker) for setup.

### Changed
- **Breaking:** Renamed the `loop` workflow to `pr` and `local-loop` to `local`. Use `/bs-run pr` and `/bs-run local` instead of `/bs-run loop` and `/bs-run local-loop`, rename any `.bootstrap/flows/loop/` or `.bootstrap/flows/local-loop/` overrides (and their `"name"`) to `pr/` and `local/`, then re-run `bs install` and `bs sync`.
- **Breaking:** `/bs-run exec` now runs a plan task by task on its `feat/<plan-slug>` branch and opens a single PR at the end, instead of one PR per phase (`--auto` is no longer needed and `--phase` is now `--task-id`). Merge or close any open phase PRs first, then re-run `bs install` and `bs sync`.
- **Breaking:** `--pairing`, `--implementer-model`, `--reviewer-model`, per-provider default models, and automatic fix escalation are gone. Name each role's model in `BS_IMPLEMENTER`, `BS_REVIEWER`, and `BS_FIXER` (or `--implementer`, `--reviewer`, `--fixer` as `<provider>:<model>`); `bs models` lists any old settings left in your `models.env`. Upgrade with `./install.sh`: an older `bs install` stops on the removed default models file.
- **Breaking:** Reviews now sort findings into Blocking (fix before merge), Follow-up (an old bug outside the task, logged for later), and Nit, replacing High, Medium, Low, and Out of Scope. Re-run `./install.sh` and restart any review that was mid-pass; review state already saved in open PRs keeps working.
- **Breaking:** Orchestrated workflows (`/bs-run exec`, `/bs-run pr`, `/bs-run local`, and T3 Code `/bs-review`) now run through T3 Code child threads instead of native harness subagents, giving every worker explicit model and effort selection. Re-run `./install.sh` and run them inside T3 Code, or use standalone `/bs-review`, `/bs-plan`, `/bs-task`, and `/bs-probe` inline outside T3 Code.
- **Breaking:** Retired `/bs-loop` and `/bs-exec` (as well as `/design-plan`, `/execute-plan`, and `/dev-loop`) in favor of `/bs-run pr` and `/bs-run exec`, with declarative workflow definitions and rules surfaced by `bs next`. Re-run `./install.sh` to install `/bs-run` and remove `/bs-loop` and `/bs-exec`; delete any leftover `design-plan`, `execute-plan`, or `dev-loop` skill folders by hand.
- **Breaking:** Plan phase PRs now wait for CI like any other PR, and plan branches no longer run separate CI between phases. In repositories created earlier, remove the CI workflow `if:` rule that skips `-phase-` PRs.
- **Breaking:** The agent container no longer starts the web IDE without authentication. Set `PASSWORD` (or `HASHED_PASSWORD`), or set `CODE_SERVER_AUTH=none` explicitly if you intend to leave it open.
- **Stricter review, triage, and git safety**: PR workflows require a clean working tree (listing uncommitted files instead of touching them), persist review passes and decisions in the PR description for reliable resumes, ask for your decision—even under `--auto`—only when a blocking finding is one you may accept (behaviour the plan prescribes, or a loosened check), and record old bugs outside the task as follow-ups instead of pausing. Ad-hoc `/bs-task` and `/bs-review` work safely alongside uncommitted edits.
- **Faster phases with fewer redundant test runs**: Each phase normally runs the full test suite once, docs-only review fixes run format and lint instead of the full suite, and partial or skipped test runs no longer count as passing.
- **Leaner worker context & unified `bs` CLI**: Workers load short role-specific briefs that state each rule once, while orchestrated workflows run on an explicit state-machine schema and unified `bs` CLI (`bs next`, `bs prompt`, `bs schema`, and git/plan/PR helpers) that enforces gates and carries review state across passes. Re-run `./install.sh` (not `bs install`: an older install cannot find the CLI's new place in the repo) to pick up the updated CLI, skills, and `~/.local/bin/bs` link.
- **Human-readable docs & cleaner planning workspace**: User-facing docs, changelogs, commits, and PR summaries stay in plain prose while agent-focused detail lives in plans, and completed continuous plans are archived automatically.

### Fixed
- **Worktree compatibility**: Workflows now work reliably from git worktrees (such as T3 Code threads) without diffing stale local base branches, breaking on branches checked out elsewhere, or failing to isolate throwaway probes.
- **PR CI & merge reliability**: All-skipped CI checks and merge conflicts are reported accurately instead of passing or appearing unconfigured, and a green CI run no longer marks a PR ready or flips its gate to passed while the review is still blocked by defects. `/bs-run exec` merges base-branch updates before opening the final PR so parallel plans stay mergeable.
- **Complete PR descriptions again**: Phase and task PRs once more open with a Summary, the completed tasks from the plan, the quality gates that ran, and the implementer's deviations and changed tests above the review report. The new `bs pr body` command builds the description, so it no longer depends on the orchestrator remembering the format.
- **Exec stops for skipped CI and reports the final PR**: `/bs-run exec` now asks before merging a phase whose CI skipped every check, even with `--auto`, instead of merging it silently, and it ends by reporting the open final PR instead of saying the plan was already completed. `bs schema --validate` now rejects workflow steps that `bs next` can never reach, and reviewers no longer log input the language itself rejects as a follow-up bug.
- **Safer sync & installer cleanup**: `bs sync` reports and leaves untouched any neighboring repository that does not use bootstrap-managed rules, and `bs install` removes skills and helpers that are no longer shipped.
- **Review accuracy & regression protection**: Reviews now verify rewritten tests preserve their invariants, catch partial fixes and fix regressions, avoid blaming moved untouched code for old bugs, and scope extra user-granted fix reviews strictly to the new fix.
- **Docker container stability**: Claude Code settings now survive rebuilds, unknown `ENABLED_WORKERS` entries fail the build instead of being silently ignored, and T3 Code logs stay capped while running.

<!-- Add changes here as you work. When cutting a milestone, move this block to a calendar section:
## [YYYY-MM]
### Added / Changed / Fixed / Removed
- ...
-->
