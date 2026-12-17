"""Deterministic fresh-context worker prompt builder (`bs prompt <role>`)."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli.plan import parse_plan_info
from bs_cli.pr import _fetch_body, load_state
from bs_cli.review import PASS1_SECTIONS, PASSN_SECTIONS
from bs_cli.schema import resolve_role_doc
from bs_cli.util import BsError, has_ref, load_paths, print_json, repo_root, run_git

_PROMPT_USAGE = """\
Usage: bs prompt <role> [options]
  Built-in roles: implementer | phase-implementer | reviewer | fixer | verifier
  Custom roles resolve from <repo>/.bootstrap/roles/role-<name>.md (or workflows/roles/).
  --repo <dir>             Target repository root (default: current git repo root)
  --branch <name>          Working branch (default: current git branch)
  --base <ref>             Base branch or ref (e.g. main or origin/main)
  --plan <plan-file>       Plan file path (repo-relative)
  --phase <N>              Phase number (for phase-implementer)
  --phase-name <name>      Phase title (auto-read from --plan if omitted)
  --task <text>            Standalone task description (for implementer or custom role)
  --pass <N>               Pass number for verifier (default: 2)
  --target <diff-cmd>      Diff command for reviewer (e.g. `git diff origin/main...HEAD`)
  --workdir <dir>          Review workdir for reviewer (default: --repo)
  --untracked <csv|none>   Comma-separated untracked files for reviewer (default: none)
  --findings-file <path>   File containing findings for fixer / verifier / custom role
  --extra-file <path>      Optional file with verbatim sightings / deviations / prior attempts
  --fix-shas <csv>         Explicit fix commit SHAs for verifier (else read from PR state)
  --deferred <item>        Repeatable deferred item (supplements/overrides PR state)
  --kept-gate <item>       Repeatable kept gate change (supplements/overrides PR state)
  --var <key=value>        Repeatable custom field line included in rendered prompt
  --no-pr-state            Do not query `gh` for PR triage state in verifier prompt
  --host <provider>        Host provider (agy|claude|codex|pi|copilot) to resolve skill paths
  --probe-skill <path>     Explicit path to bs-probe SKILL.md
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_PROMPT_NEXT = "fix the call (bs prompt <role> ...), then retry"


def _resolve_probe_skill(paths: dict[str, Any], host: str, explicit: str) -> str:
    if explicit:
        return explicit
    hosts = paths.get("hosts", {})
    if host and host in hosts and "bs-probe" in hosts[host]:
        return hosts[host]["bs-probe"]
    if "bs-probe" in paths.get("skills", {}):
        return paths["skills"]["bs-probe"]
    for host_skills in hosts.values():
        if isinstance(host_skills, dict) and "bs-probe" in host_skills:
            return host_skills["bs-probe"]
    return "bs-probe"


def _read_optional_file(path: str, flag: str) -> str:
    if not path:
        return ""
    if not os.path.isfile(path):
        raise BsError(2, f"bs prompt: {flag} not found: {path}", _PROMPT_NEXT)
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def _remote_base(base: str, repo: str = "") -> str:
    if not base:
        if repo and not has_ref("origin/main", repo) and has_ref("main", repo):
            return "main"
        return "origin/main"
    if base.startswith("origin/") or "..." in base:
        return base
    if repo and not has_ref(f"origin/{base}", repo) and has_ref(base, repo):
        return base
    return f"origin/{base}"


def _append_vars_and_extra(lines: list[str], extra: str, custom_vars: dict[str, str] | None = None) -> str:
    if custom_vars:
        for k, v in custom_vars.items():
            lines.append(f"- `{k}`: `{v}`")
    if extra:
        lines.append(f"\n{extra}")
    return "\n".join(lines)


def _reply_format(sections: tuple[str, ...], tail: str) -> str:
    """Last prompt line: the required reply headings, placed after any leads so a worker sees it last."""
    heads = ", ".join(f"`### {h}`" for h in sections)
    return (
        f"\nReply format (`bs review check` rejects a reply missing any of these headings): {heads}. "
        f"Keep every heading even when it has no items (write `None` under it){tail}."
    )


def build_prompt(role: str, opts: dict[str, Any]) -> str:
    paths = load_paths()
    probe_skill = _resolve_probe_skill(paths, opts.get("host", ""), opts.get("probe_skill", ""))

    repo = opts.get("repo", "")
    if not repo:
        repo = repo_root(prefix="bs prompt", next_action=_PROMPT_NEXT)

    role_doc = resolve_role_doc(role, paths.get("docs", {}), repo_dir=repo)
    if not role_doc:
        raise BsError(
            2,
            f"bs prompt: unknown role '{role}' (no brief in workflows/roles/ or .bootstrap/roles/role-{role}.md)",
            _PROMPT_NEXT,
        )

    branch = opts.get("branch", "")
    if not branch:
        res = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo)
        if res.returncode == 0:
            branch = res.stdout.strip()

    base = opts.get("base", "")
    plan = opts.get("plan", "")
    phase = opts.get("phase", "")
    phase_name = opts.get("phase_name", "")
    task = opts.get("task", "")
    extra = _read_optional_file(opts.get("extra_file", ""), "--extra-file")
    findings = _read_optional_file(opts.get("findings_file", ""), "--findings-file")

    if role in ("implementer", "phase-implementer"):
        if not branch or not base:
            raise BsError(2, f"bs prompt {role}: requires --branch and --base", _PROMPT_NEXT)
        role_label = "Phase Implementer" if role == "phase-implementer" else "Implementer"
        if plan and phase:
            if not phase_name:
                try:
                    info = parse_plan_info(repo, plan)
                    if str(info.get("phase")) == str(phase) and info.get("phase_name"):
                        phase_name = info["phase_name"]
                except BsError:
                    pass
            name_part = f" ({phase_name})" if phase_name else ""
            work = f"Phase {phase}{name_part} of {plan}"
        elif task:
            work = f"standalone task: {task}"
        else:
            raise BsError(
                2,
                f"bs prompt {role}: requires either (--plan and --phase) or --task",
                _PROMPT_NEXT,
            )
        lines = [
            f"You are a dispatched fresh-context worker ({role_label}); do not spawn or dispatch any subagents. Read `{role_doc}` and follow it.",
            f"- `TARGET_REPO`: `{repo}`",
            f"- `WORKING_BRANCH`: `{branch}` (checked out; commit only there, never on `{base}`), `BASE_BRANCH`: `{base}`",
            f"- Work: {work}",
            f"- `PROBE_SKILL`: `{probe_skill}`",
        ]
        return _append_vars_and_extra(lines, extra, opts.get("vars"))

    if role == "reviewer":
        workdir = opts.get("workdir", "") or repo
        diff_target = opts.get("target", "")
        if not diff_target:
            if not base:
                raise BsError(2, "bs prompt reviewer: requires --target or --base", _PROMPT_NEXT)
            rb = _remote_base(base, repo)
            diff_target = f"git diff {rb}...HEAD"
            base_ref = rb
        else:
            base_ref = base or "origin/main"
        untracked_raw = opts.get("untracked", "none") or "none"
        untracked_lines = (
            "none"
            if untracked_raw == "none"
            else "\n".join(p.strip() for p in untracked_raw.split(",") if p.strip()) or "none"
        )
        plan_disp = plan if plan else "none"
        pass_label = f"Code Reviewer (Pass {opts['pass_num']})" if opts.get("pass_num") else "Code Reviewer"
        lines = [
            f"You are a dispatched fresh-context worker ({pass_label}); do not spawn or dispatch any subagents. Read `{role_doc}` and follow it.",
            f"- `REVIEW_WORKDIR`: `{workdir}`",
            f"- `DIFF_TARGET`: `{diff_target}`, `BASE`: `{base_ref}`",
            f"- `PLAN_FILE`: `{plan_disp}`",
            f"- `PROBE_SKILL`: `{probe_skill}`",
            "- New untracked files to review in full (one path per line, or `none`):",
            "  ```",
            *[f"  {u}" for u in untracked_lines.splitlines()],
            "  ```",
        ]
        body = _append_vars_and_extra(lines, extra, opts.get("vars"))
        return body + "\n" + _reply_format(PASS1_SECTIONS, ", and end with `LGTM` when `### High` and `### Medium` are empty")

    if role == "fixer":
        if not branch or not base:
            raise BsError(2, "bs prompt fixer: requires --branch and --base", _PROMPT_NEXT)
        rb = _remote_base(base, repo)
        findings_block = findings or "(paste Pass 1 High/Medium findings)"
        lines = [
            f"You are a dispatched fresh-context worker (Defect Fixer); do not spawn or dispatch any subagents. Read `{role_doc}` and follow it.",
            f"- `TARGET_REPO`: `{repo}`",
            f"- `WORKING_BRANCH`: `{branch}` (checked out), `BASE`: `{rb}`",
            f"- Findings to fix:\n{findings_block}",
            f"- `PROBE_SKILL`: `{probe_skill}`",
        ]
        return _append_vars_and_extra(lines, extra, opts.get("vars"))

    if role == "verifier":
        if not branch or not base:
            raise BsError(2, "bs prompt verifier: requires --branch and --base", _PROMPT_NEXT)
        rb = _remote_base(base, repo)
        pass_num = opts.get("pass_num", 2) or 2

        pr_fix_shas: list[str] = []
        pr_deferred: list[str] = []
        pr_kept_gate: list[str] = []
        if not opts.get("no_pr_state"):
            body = _fetch_body(branch, cwd=repo)
            st, _ = load_state(body)
            pr_fix_shas = st["fix_shas"]
            pr_deferred = st["deferred"]
            pr_kept_gate = st["gate_changes_kept"]

        fix_shas_val = opts.get("fix_shas", "") or (",".join(pr_fix_shas) if pr_fix_shas else "none")
        deferred_items = list(pr_deferred)
        for d in opts.get("deferred", []):
            if d not in deferred_items:
                deferred_items.append(d)
        kept_gate_items = list(pr_kept_gate)
        for kg in opts.get("kept_gate", []):
            if kg not in kept_gate_items:
                kept_gate_items.append(kg)

        deferred_str = "; ".join(deferred_items) if deferred_items else "none"
        kept_gate_str = "; ".join(kept_gate_items) if kept_gate_items else "none"
        findings_block = findings or "none"
        extra_block = extra or "none"

        lines = [
            f"You are a dispatched fresh-context worker (Code Reviewer (Pass {pass_num})); do not spawn or dispatch any subagents. Read `{role_doc}` and follow it.",
            f"- `TARGET_REPO`: `{repo}`",
            f"- `WORKING_BRANCH`: `{branch}`, `BASE`: `{rb}`",
            f"- Findings to verify:\n{findings_block}",
            f"- Fix commits: `{fix_shas_val}`",
            f"- Gate changes the user kept: {kept_gate_str}",
            f"- Deferred: {deferred_str}",
            f"- `Defect Fixer` `### Side Sightings`, `### Unconfirmed`, `### Tests Changed`, and `### Gate Changes`: {extra_block}",
            f"- `PROBE_SKILL`: `{probe_skill}`",
        ]
        body = _append_vars_and_extra(lines, "", opts.get("vars"))
        return body + "\n" + _reply_format(
            PASSN_SECTIONS, "; add `### Missed`, `### Out of Scope`, or `### Unconfirmed` only when they have items"
        )

    # Generic custom role prompt (resolved from .bootstrap/roles/role-<name>.md or shared docs)
    lines = [
        f"You are a dispatched fresh-context worker ({role}); do not spawn or dispatch any subagents. Read `{role_doc}` and follow it.",
        f"- `TARGET_REPO`: `{repo}`",
    ]
    if branch:
        lines.append(f"- `WORKING_BRANCH`: `{branch}`")
    if base:
        lines.append(f"- `BASE`: `{_remote_base(base, repo)}`")
    if task:
        lines.append(f"- `TASK`: `{task}`")
    if plan:
        lines.append(f"- `PLAN_FILE`: `{plan}`")
    if phase:
        lines.append(f"- `PHASE`: `{phase}`")
    lines.append(f"- `PROBE_SKILL`: `{probe_skill}`")
    if findings:
        lines.append(f"- Findings:\n{findings}")
    return _append_vars_and_extra(lines, extra, opts.get("vars"))


def cmd_prompt(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help") or not re.fullmatch(r"[A-Za-z0-9._-]+", args[0]):
        raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)

    role = args[0]
    rest = args[1:]
    opts: dict[str, Any] = {"deferred": [], "kept_gate": [], "vars": {}, "no_pr_state": False}
    val_flags = {
        "--repo": "repo",
        "--branch": "branch",
        "--base": "base",
        "--plan": "plan",
        "--phase": "phase",
        "--phase-name": "phase_name",
        "--task": "task",
        "--target": "target",
        "--workdir": "workdir",
        "--untracked": "untracked",
        "--findings-file": "findings_file",
        "--extra-file": "extra_file",
        "--fix-shas": "fix_shas",
        "--host": "host",
        "--probe-skill": "probe_skill",
    }

    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in val_flags:
            if i + 1 >= len(rest):
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            opts[val_flags[arg]] = rest[i + 1]
            i += 2
        elif arg == "--pass":
            if i + 1 >= len(rest) or not rest[i + 1].isdigit() or int(rest[i + 1]) <= 0:
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            opts["pass_num"] = int(rest[i + 1])
            i += 2
        elif arg == "--defer":
            if i + 1 >= len(rest) or not rest[i + 1].strip():
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            opts["deferred"].append(rest[i + 1])
            i += 2
        elif arg == "--keep-gate":
            if i + 1 >= len(rest) or not rest[i + 1].strip():
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            opts["kept_gate"].append(rest[i + 1])
            i += 2
        elif arg == "--var":
            if i + 1 >= len(rest) or "=" not in rest[i + 1]:
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            k, v = rest[i + 1].split("=", 1)
            if not k.strip():
                raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
            opts["vars"][k.strip()] = v
            i += 2
        elif arg == "--no-pr-state":
            opts["no_pr_state"] = True
            i += 1
        elif arg in ("-h", "--help"):
            raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)
        else:
            raise BsError(2, _PROMPT_USAGE, _PROMPT_NEXT)

    text = build_prompt(role, opts)
    if json_mode:
        print_json({"role": role, "prompt": text})
    else:
        print(text)
    return 0
