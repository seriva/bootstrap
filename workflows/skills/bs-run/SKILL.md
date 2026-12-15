---
name: bs-run
description: "Generic driver for any declarative JSON workflow schema in workflows/flows/ or per-repo .bootstrap/flows/."
---

# Generic Workflow Runner (bs-run)

Invoking `/bs-run <workflow> [options]` drives any named workflow in `workflows/flows/<name>/workflow.json`, `<repo>/.bootstrap/flows/<name>/workflow.json`, or `--schema <path>`, and authorizes the git/PR operations that workflow's schema directs.
- Core: `{{BS_CONVENTIONS_CORE}}`; writer: `{{BS_CONVENTIONS_WRITER}}`; dispatch/states/CI: `{{BS_DISPATCH}}`; driven by `"{{BS_CLI}}" next`.

## Must not break
1. **Follow `bs next` and its `RULE` lines strictly.** Never skip or mask quality gates, and verify every dispatched writer per **Verify** (dispatch).
2. **Never touch the user's uncommitted files.** Dirty tree → stop and list the paths (see **Interrupted worker** (dispatch) if a worker left them).
3. **Only pass `--fact key=value` from explicit user answers or observed results.** Never invent approvals or gate outcomes.
4. **Never review your own diff.** Dispatched `reviewer` / `verifier` roles always run in fresh T3 Code threads (`delegate_task`) unless the schema routes `run_inline` (none reachable → `PENDING_REVIEW`).

## Driver Loop

1. **Setup**: resolve `$TARGET_REPO` and read `AGENTS.md` (**Target** (conventions-core)). Parse `<workflow>` (or `--schema <path>`), forward common options (`--branch`, `--base`, `--plan`, `--phase`, `--target`, `--fact key=value`, `--pairing`, `--implementer`, `--reviewer`, `--implementer-model`, `--reviewer-model`), and map any user-supplied boolean workflow flags (`--flag`) to `--fact flag=true` (`-` -> `_`). Missing workflow name and `--schema` → run `"{{BS_CLI}}" schema --format text` to list available workflows and ask the user.
2. **Step Loop**: run `"{{BS_CLI}}" next --workflow "<workflow>" --host "$HOST_PROVIDER" --reachable "$REACHABLE"` (plus `--host-model`, `--schema`, and forwarded flags), obey every emitted `RULE`, and execute `ACTION`:
   - `dispatch` → render via `NEXT_CMD` (`"{{BS_CLI}}" prompt ...`) and dispatch via `delegate_task` (**Dispatch** (dispatch)); when `VERIFY=writer`, run **Verify** (dispatch) after the worker replies, and when `VERIFY=readonly`, verify the working tree hash is unchanged.
   - `run_command` → execute `NEXT_CMD` / `next:`.
   - `run_workflow` → run the named child workflow (`NEXT_CMD` or `/bs-run <child>`), then continue.
   - `run_inline` → read the role's brief in `$TARGET_REPO` and execute it inline.
   - `ask_user` → ask the user once, then re-run `next` with `--fact key=value`.
   - `stop` → report the `next:` summary and any PR URL, then stop.
