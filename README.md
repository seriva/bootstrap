# Agentic Development Bootstrap

A workflow runner, project starter kit, and Docker setup for coding agents (Claude Code, Antigravity, Codex, and Pi). It keeps agents testing, using fresh-context reviews, and checking CI instead of marking their own homework.

What is included:
- **Workflow engine (`bs` CLI + JSON schemas + Markdown rules)**: Evaluates live git, plan, and PR state against declarative state machines so workflows stay resumable, inspectable, and customizable per repo.
- **Built-in workflows (`./install.sh`)**: `/bs-plan` and `/bs-run` (`exec`, `pr`, `local`) for planned or automated work, plus `/bs-probe`, `/bs-task`, and `/bs-review` for quick local changes.
- **Project scaffold and rule sync (`bs init`, `bs sync`)**: Sets up `AGENTS.md`, pre-commit hooks (`lefthook`), CI, and `plans/`, and keeps shared rules synced across sibling repos.
- **Docker server (`docker/`)**: Container running **T3 Code**, web VS Code (`code-server`), and worker CLIs pre-configured.

---

## Quick Start

### 1. Install the tools

**Local machine** (requires `bash`, `git`, `python3`, and `gh` for PR workflows):

```bash
cd ~/dev/bootstrap
./install.sh
```

This detects the AI tools you have installed and copies the `bs` command (`~/.local/bin/bs`), workflow schemas, role briefs, the project scaffold, and slash commands. After pulling updates, run `bs install` (or `./install.sh` again) to upgrade and remove old skills.

**Docker server**:

```bash
cd ~/dev/bootstrap/docker
cp .env.example .env   # set PASSWORD in .env
docker compose up -d
docker compose exec agent t3-pair
```

Open the URL printed by `t3-pair` to use T3 Code from your laptop or phone.

### 2. Initialize a repository

```bash
# Continuous release (apps, sites, games, services)
bs init ~/dev/my-app --type continuous

# Versioned release (libraries, compilers, packages with SemVer)
bs init ~/dev/my-lib --type versioned
```

`bs init` stops if any target file already exists; pass `--force` to overwrite.

### 3. Configure the pre-commit gate

1. Replace every `[PLACEHOLDER]` in `AGENTS.md` and `.github/workflows/ci.yml` (and remove `.github/dependabot.yml` if you do not use npm).
2. Add your format, lint, and test commands to `lefthook.yml` and mirror them under **Commands** in `AGENTS.md`. Keep `extends: - lefthook-bootstrap.yml` for the commit-message check.
3. Install [lefthook](https://github.com/evilmartians/lefthook) (`lefthook install`) and [gitleaks](https://github.com/gitleaks/gitleaks) 8.19+.

Commits stay blocked until your gate commands are filled in.

---

## How the Engine Works (`bs` + Schemas)

```mermaid
flowchart LR
    User["You (/bs-run, /bs-review)"] --> Skill["Skill Driver (SKILL.md): auth, T3 Code dispatch, rule execution"]
    Skill -->|"bs next / bs prompt"| CLI["bs CLI (engine + helpers)"]
    Schemas["Flow Schemas (workflows/flows/<name>/ or .bootstrap/flows/<name>/)"] -->|"states, facts & verify"| CLI
    Rules["Markdown Rules (rules.md inside each flow dir)"] -->|"rules_ref sections"| CLI
    Roles["Role Briefs (workflows/roles/ or .bootstrap/roles/)"] -->|"worker briefs"| CLI
    Truth["Live Ground Truth (git, plans/, PR body, XDG cache)"] -->|"capability facts"| CLI
    CLI -->|"ACTION + VERIFY + NEXT_CMD + RULE + next:"| Skill
    Skill -->|"delegate_task"| Workers["Fresh Workers"]
    Workers -->|"commits, gates, findings"| Truth
```

- `bs next` reads live git state, `plans/`, PR bodies, and out-of-repo gate checkpoints (`${XDG_STATE_HOME:-~/.local/state}/bootstrap/runs/`) on every step, so interrupted runs resume cleanly without leaving temp files in your repo.
- Dispatched workers read only their short `role-*.md` brief and shared conventions instead of orchestrator skills.
- Every `bs` subcommand supports `--json` and ends errors with a `next: <action>` line instead of a Python traceback (`bs gate run` passes through the wrapped command's exit code directly).

### Inspecting and debugging with `bs`

You do not normally run `bs` by hand, since skills call it for you. These commands are useful for checking status or debugging custom workflows (run `bs --help` for the full helper list):

```bash
bs next --workflow pr                   # Where bootstrap thinks this branch is right now
bs plan state active                    # Active plans (Draft or In Progress)
bs plan state plans/auth-plan.md        # A plan's next unchecked task
bs schema --workflow pr --format mermaid
bs schema --validate                    # Validate built-in and .bootstrap/flows/ files
```

---

## Built-in Workflows

```mermaid
flowchart TD
    subgraph Guide["1. Plan Before Coding"]
        DP["/bs-plan<br/>Probes & drafts plan"] --> DPreview["/bs-plan review<br/>Fresh session / model audit"]
        DPreview --> Plan["plans/…-plan.md<br/>Signed-off spec"]
    end

    subgraph Auto["2. Execution"]
        Plan --> EP["/bs-run exec<br/>Runs task by task on feat/&lt;slug&gt;"]
        EP --> DL["/bs-run local<br/>Fresh worker -> Task gate -> 2-pass review"]
        DL -->|"Task reviewed"| EP
    end

    EP -->|"All tasks done: Full gate"| Final["Final PR into main<br/>CI runs, you review & merge"]
    DL -->|"Still blocking after pass 2"| Human["Halts on branch, you step in"]
    Human -.->|"Resolved: re-run /bs-run exec"| EP
    DL -.->|"Logs out-of-scope bugs"| FU["plans/follow-ups.md"]
    FU -.->|"Schedule later with /bs-plan follow-ups"| DP
```

| Command | When to use it | Result |
| :--- | :--- | :--- |
| `/bs-plan` | Multi-file features, bug clusters, and refactors (`review` audits a draft; `follow-ups` schedules logged bugs) | Verified plan in `plans/` |
| `/bs-run exec` | Running an entire plan task-by-task on `feat/<plan-slug>` | Fresh worker + local review per task, then one Full-gated PR |
| `/bs-run pr` | Taking a standalone task from failing test to ready PR | Tested, 2-pass reviewed, CI-checked PR |
| `/bs-run local` | Same fresh-context TDD + 2-pass review flow locally without `git push`, `gh`, or a PR | Tested, reviewed local branch |
| `/bs-run <name>` | Running your own global or per-repo workflow schema | Executes custom workflows end to end |
| `/bs-task` | Single-task TDD edit on your current branch (works with uncommitted edits; no PR) | Verified local changes |
| `/bs-review` | Code review of uncommitted changes, a branch range, or a PR | `Blocking`, `Follow-up`, and `Nit` report |
| `/bs-probe` | Read-only debugging to confirm root cause before changing files | Root cause, repro, and affected callers |

Agents never commit on their own. Invoking `/bs-run` grants permission to branch, commit, push, and manage PRs according to that workflow.

### 1. Plan first with `/bs-plan`
Probes the repo before drafting architecture notes, scope boundaries, and a flat list of small TDD tasks. Stops if there is an open trade-off for you to decide, and waits for you to commit the plan before running execution.

```text
/bs-plan Add WebSocket reconnection with exponential backoff
/bs-plan in my-app: Support OAuth PKCE login
/bs-plan review plans/v1.8.0/auth-plan.md
/bs-plan follow-ups plans/v1.8.0/auth-plan.md
```

### 2. Run plans with `/bs-run exec`
Creates or checks out `feat/<plan-slug>`, runs each unchecked task in its own fresh `/bs-run local` (fresh implementer + fresh 2-pass review scoped strictly to that task's diff), then merges updates from `main`, runs the Full gate once, marks the plan complete, pushes, opens the final PR, and waits for CI:

```text
/bs-run exec plans/v1.8.0/auth-plan.md
```
The final PR into `main` is always left for you to review and merge; the run ends by reporting its URL and CI result. Existing plans that contain `### Phase` headings keep working as flat task lists.

If your working tree is dirty on the plan branch, `/bs-run exec` lists the files without touching them and prompts via your tool's interactive question UI to hand interrupted-worker WIP to a fresh worker (or re-run manually with `--fact resume_wip=true`, `resume_wip=implementer`, or `resume_wip=fixer`), discard it after confirmation, or stop; off the plan branch, it stops and lists the files. It halts immediately if any task ends blocked by unresolved bugs or an unreachable reviewer, or if the final gate or CI fails. Re-running `/bs-run exec` never skips an unreviewed commit: it resumes review on an interrupted task, stays blocked until a fix is committed, and advances to the next unchecked task only after review passes.

### 3. Deliver a standalone task with `/bs-run pr` or `/bs-run local`
Runs inside **T3 Code** using separate fresh-context workers so the reviewer never shares the implementer's context:

1. Creates a `<type>/<task-slug>` branch if you start on `main`, runs a fresh implementer with TDD, and verifies commits and gates.
2. Runs an independent Pass 1 review backed by runnable probes, which sorts every finding three ways. **Blocking**: the diff caused it, it is part of what the task set out to do, or it is a release problem (wrong docs, an undocumented breaking change, lost test coverage, a weakened check). **Follow-up**: a real bug that fails the same way without this change. **Nit**: style and wording. Blocking findings get one automatic fix turn and a fresh Pass 2 check; anything still blocking stops and leaves the PR in Draft.
3. Logs follow-ups in `plans/follow-ups.md` with repros instead of expanding the diff, and keeps nits in the PR description. It asks you once before accepting anything the plan prescribed or any weakened check instead of fixing it.
4. `pr` pushes, opens a Draft PR, writes the review report, and waits for GitHub CI before marking it ready. `local` skips `git push` and `gh` and finishes on your local branch.

```text
/bs-run pr Fix race condition in session cleanup
/bs-run local Fix race condition in session cleanup
```

### 4. Quick local work (`/bs-probe`, `/bs-task`, `/bs-review`)
For everyday edits on your current branch with no clean-tree check or PR:

```text
/bs-probe Why does config merge drop nested overrides?
/bs-task Fix nested config merge in loader.go
/bs-review                    # Local commits + uncommitted changes
/bs-review #42                # Pull request #42
/bs-review main...feat/x      # Branch range
/bs-review --reviewer claude  # Review with another provider
```
`/bs-task` commits only when asked (and only its own files), and `/bs-review` warns without modifying anything if your tree changes during review.

### Choosing models
Each role (implementer, reviewer, defect fixer) runs on a route: a provider and, optionally, a model and an effort, written `<provider>[:<model>][@<effort>]` (provider is `claude`, `agy`, `codex`, `pi`, or `host` for your current tool). Set the routes you want in `${XDG_CONFIG_HOME:-~/.config}/bootstrap/models.env`. `bs` reads it on every run, so changes apply without reinstalling:

```sh
# low tier (default)
BS_IMPLEMENTER="pi:strata/qwen4-iq3"
BS_REVIEWER="pi:strata/qwen4-iq3"

# high tier (--tier high, and automatic end-of-plan final review on default low-tier exec)
BS_IMPLEMENTER_HIGH="claude:claude-opus-5-5"
BS_REVIEWER_HIGH="claude:claude-opus-5-5"
```

To set a role's effort, end its route with `@<effort>`: one of `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`, passed to providers that support it. Without it, a role runs at `high` (defect fix turns always run on the active tier's implementer, at `high` effort):

```sh
BS_IMPLEMENTER="pi:strata/qwen4-iq3@high"
```

A role you leave unset runs on your current tool with its current model (and an unset `*_HIGH` key falls back to the low key). When `BS_REVIEWER_HIGH` is set, `/bs-run exec` on the default `low` tier automatically runs one end-of-plan holistic review cycle at `--tier high` over the full branch diff before opening the final PR (skipped when `BS_REVIEWER_HIGH` is unset or when running `/bs-run exec --tier high`). To switch tiers or routes for one run:

```text
/bs-run exec --tier high
/bs-run pr --reviewer agy:gemini-4-hydrogen Fix race condition in session cleanup
/bs-review --tier high
```

To check what each role will run, at what effort, and where that came from:

```sh
bs models --host pi                       # add --reachable claude,pi to match a run
```

It warns about settings `bs` no longer reads, Pi models missing from `~/.pi/agent/models.json`, and a reviewer that runs the same route as the implementer it reviews. Orchestrated runs (`/bs-run exec`, `/bs-run pr`, `/bs-run local`, and T3 Code `/bs-review`) require **T3 Code (`delegate_task`)**. Outside T3 Code, use `/bs-plan`, `/bs-task`, standalone `/bs-review`, and `/bs-probe`.

A provider or model you asked for never swaps silently: if it is unavailable, the run stops and tells you. A reviewer from your `models.env` that is unreachable pauses the run for review instead.

---

## Custom Workflows

You can add a new workflow or override a built-in one in a dedicated folder without editing Python or creating a new skill:

- Per-repository flow: `<repo>/.bootstrap/flows/<name>/workflow.json` (takes priority over global flows of the same name)
- Per-repository rules: `<repo>/.bootstrap/flows/<name>/rules.md` (referenced via `"rules_ref": "rules.md#<section>"` as bullet lists under `## <section>`)
- Per-repository roles: `<repo>/.bootstrap/roles/role-<role>.md` (set `"route_role": "implementer" | "fixer" | "reviewer"` in the state)
- Global flows & rules: `workflows/flows/<name>/workflow.json` and `rules.md` (deployed by `bs install`)

For example, `<repo>/.bootstrap/flows/hotfix/workflow.json` defines an approval-gated release check:

```json
{
  "$schema": "../workflow.schema.json",
  "schema_version": 1,
  "name": "hotfix",
  "facts": ["git", "pr"],
  "start_state": "gate_check",
  "rules": [
    "Keep the hotfix minimal; log unrelated cleanup in plans/follow-ups.md."
  ],
  "states": {
    "gate_check": {
      "description": "Check whether the hotfix is approved",
      "action": "evaluate",
      "transitions": [
        { "trigger": "approved", "target": "ship", "when": { "approved": true } },
        { "trigger": "need_approval", "target": "wait_approval", "when": {} }
      ]
    },
    "wait_approval": {
      "description": "Wait for human approval",
      "action": "ask_user",
      "next": "ask the user to approve the hotfix on {branch}, then re-run with --fact approved=true",
      "transitions": [
        { "trigger": "approved", "target": "ship" }
      ]
    },
    "ship": {
      "description": "Ready to ship",
      "action": "stop",
      "terminal": true,
      "next": "push {branch} and open PR against {base}"
    }
  }
}
```

Validate and run it via `/bs-run hotfix` (or inspect it with `bs`):

```bash
bs schema --schema .bootstrap/flows/hotfix/workflow.json --validate
bs next --workflow hotfix
bs next --workflow hotfix --fact approved=true
```

| Field | What it does |
| :--- | :--- |
| `facts` | Live data `bs next` collects first: `none` (no git/GitHub calls), `git`, `pr`, `plan`, or `diff` (combine in an array, e.g. `["git", "pr"]`). |
| `states` / `transitions` | State graph. Transitions with `when` route automatically top-to-bottom; transitions without `when` document the step edge after an action finishes. `bs next` re-derives the state from live facts on every call, so `bs schema --validate` rejects a non-terminal state that only transitions without `when` lead to. |
| `rules_ref` / `rules` | Markdown section reference (`"rules.md#<section>"`) or short inline list printed as `RULE` lines whenever that state is active. |
| `emit` / `emit_optional` | Workflow-wide default `KEY=value` outputs inherited by every state; states add or override keys as needed (`emit_optional` omits empty values). |
| `role` / `verify` | Built-in role (`implementer`, `fixer`, `reviewer`, `verifier`) or `.bootstrap/roles/role-<name>.md`, plus optional `"verify": "writer"` or `"readonly"`. |

Every field is documented with inline hover tooltips and autocomplete in [workflows/flows/workflow.schema.json](workflows/flows/workflow.schema.json) when you include `"$schema"`.

---

## Plans, Rules, and Multi-Repo Sync

Agent plans stay under `plans/`, keeping `README.md`, `docs/`, and `CHANGELOG.md` focused on human readers:

```text
Versioned (Libraries / Compilers):       Continuous (Apps / Sites / Services):
plans/                                   plans/
  roadmap.md                               roadmap.md
  template.md                              template.md
  follow-ups.md                            follow-ups.md
  v1.0.0/                                  archive/
    auth-redesign-plan.md                    completed-feature-plan.md
  v1.1.0/                                  active-feature-plan.md
    websocket-support-plan.md
```

`AGENTS.md` is split into two parts: Part 1 is shared across bootstrapped repos, and Part 2 holds repo-specific commands and notes. `CLAUDE.md` points to it.

```bash
cd ~/dev && bs sync       # Every repo directly under ~/dev that has an AGENTS.md
cd ~/dev/app && bs sync   # Inside a repo: just that repo
bs sync --dry-run         # Preview changes without writing
bs sync --check           # Exit 1 if anything drifted (useful in CI)
bs sync ~/dev/app         # Target specific repositories
```

`bs sync` updates `AGENTS.md` Part 1, `CLAUDE.md`, `plans/template.md`, `lefthook-bootstrap.yml`, and the managed `.gitignore` block while leaving your Part 2 rules and `lefthook.yml` alone. It copies from the installed scaffold, so after pulling bootstrap updates run `bs install` first.

---

## Supported Tools

| Tool / CLI | Skill Location | Supported Modes |
| :--- | :--- | :--- |
| Google Antigravity (`agy`) | `~/.gemini/config/skills/` | T3 Code orchestration (`/bs-run`, `/bs-review`) + local inline tools |
| Claude Code (`claude`) | `~/.claude/skills/` | T3 Code orchestration (`/bs-run`, `/bs-review`) + local inline tools |
| OpenAI Codex (`codex`) | `~/.codex/skills/` | T3 Code orchestration (`/bs-run`, `/bs-review`) + local inline tools |
| Pi (`pi`) | `~/.pi/agent/skills/` and `~/.pi/agent/prompts/` | T3 Code orchestration (`/bs-run`, `/bs-review`) + local inline tools |

---

## Docker Agent Server (`docker/`)

Container combining **T3 Code**, **code-server**, and configurable worker CLIs:

```env
CODE_SERVER_HOST_PORT=8002           # Host port for VS Code web (default 8080)
T3_HOST_PORT=8012                    # Host port for T3 Code (default 8011)
CODE_SERVER_BIND=0.0.0.0             # Expose on LAN (default 127.0.0.1)
T3_BIND=0.0.0.0                      # Expose on LAN (default 127.0.0.1)
T3_BASE_URL=http://my-host.lan:8012  # URL minted in t3-pair links
ENABLED_WORKERS=claude,codex,agy,pi  # claude, codex, agy, pi, all
```

It binds to `127.0.0.1` by default and refuses to start without `PASSWORD` (or `HASHED_PASSWORD`, unless `CODE_SERVER_AUTH=none`). You can add a worker with `docker compose exec agent harness-install codex`, upgrade in-place with `./upgrade.sh` (or `agent-upgrade` inside the container), or rebuild clean with `./rebuild.sh`. The bootstrap skills and `bs` CLI are copied into the image when it is built, so `./upgrade.sh` refreshes the worker CLIs but not bootstrap itself; after pulling bootstrap updates, rebuild with `docker compose up -d --build`.

---

## Repository Layout

```text
bootstrap/
├── cli/                The `bs` CLI: workflow engine (`next`, `schema`, `prompt`), git/plan/PR helpers, and `install`, `init`, `sync`
├── workflows/          Content the engine runs: flows, role briefs, skills, and shared docs
│   ├── flows/          Co-located workflow folders (`<name>/workflow.json` + `rules.md`, plus `workflow.schema.json`)
│   ├── roles/          Built-in worker role briefs (`role-*.md`)
│   ├── skills/         Global slash commands (`bs-plan`, `bs-run`, `bs-task`, `bs-review`, `bs-probe`)
│   └── shared/         Shared convention docs
├── docker/             Agent container (T3 Code, code-server, workers, upgrade scripts)
├── scaffold/           Starter files copied into new repositories by `bs init` and kept in sync by `bs sync`
├── install.sh          First-time install: runs `bs install` from this checkout
├── tests/              `lint.sh` (bash -n, ShellCheck, Python syntax) and Python tests (`run.py` runs them in parallel)
├── .github/workflows/  CI for this repository
└── AGENTS.md           Project guide for coding agents
```
