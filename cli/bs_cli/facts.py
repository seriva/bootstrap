"""Live fact providers for `bs next`: one collector per `"facts"` capability a workflow names."""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from bs_cli import state_cache
from bs_cli.git_ops import resolve_diff_target
from bs_cli.plan import compute_drift, list_active_plans, parse_plan_info, plan_for_branch
from bs_cli.review_state import inspect_pr
from bs_cli.util import BsError, has_ref, load_paths, run_git


def _cli_path() -> str:
    return load_paths().get("cli", "bs")


def _default_base_branch(top: str, current: str) -> str:
    if current in ("main", "master") or re.match(r"^v[0-9]", current) or current.startswith("release/"):
        return current
    sym = run_git(["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"], cwd=top).stdout.strip()
    if sym.startswith("origin/"):
        return sym[len("origin/") :]
    for cand in ("main", "master"):
        if has_ref(f"refs/remotes/origin/{cand}", top) or has_ref(f"refs/heads/{cand}", top):
            return cand
    return "main"


def _commits_ahead(top: str, base: str, branch: str) -> int:
    if not has_ref(branch, top):
        return 0
    if has_ref(f"origin/{base}", top):
        base_ref = f"origin/{base}"
    elif has_ref(base, top):
        base_ref = base
    else:
        return 0
    res = run_git(["rev-list", "--count", f"{base_ref}..{branch}"], cwd=top)
    if res.returncode != 0:
        return 0
    try:
        return int(res.stdout.strip() or "0")
    except ValueError:
        return 0



def _resolve_base_ref(top: str, base: str) -> str:
    if has_ref(f"origin/{base}", top):
        return f"origin/{base}"
    if has_ref(base, top):
        return base
    return f"origin/{base}"


def _git_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`git`: branch, base, dirty tree, commits ahead, and whether HEAD passed a recorded gate."""
    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
    branch = opts.get("branch", "") or current
    base = opts.get("base", "") or _default_base_branch(top, current)
    plan = opts.get("plan", "")
    phase = opts.get("phase", "")
    since = str(opts.get("extra_facts", {}).get("since", "") or opts.get("since", ""))

    dirty = bool(run_git(["status", "--porcelain"], cwd=top).stdout.strip()) or os.path.lexists(
        os.path.join(top, ".probes")
    )
    ahead = _commits_ahead(top, since or base, branch)
    head_full = run_git(["rev-parse", branch], cwd=top).stdout.strip() if has_ref(branch, top) else ""
    head_gated = bool(head_full and state_cache.is_head_gated(top, branch, head_full))

    extra_prompt_flags = ""
    if plan:
        extra_prompt_flags += f' --plan "{plan}"'
    if phase:
        extra_prompt_flags += f' --phase "{phase}"'

    facts.update(
        {
            "branch": branch,
            "base": base,
            "base_ref": _resolve_base_ref(top, base),
            "on_base_branch": bool(branch == base),
            "since": since,
            "dirty": dirty,
            "commits_ahead": ahead,
            "head_full": head_full,
            "head_short": head_full[:7],
            "head_gated": head_gated,
            "plan": plan,
            "phase": int(phase) if str(phase).isdigit() else phase,
            "implement_role": "phase-implementer" if (plan or phase) else "implementer",
            "extra_prompt_flags": extra_prompt_flags,
            "plan_flag": f' --plan "{plan}"' if plan else "",
            "pr_body_scope": f'--plan "{plan}" --phase "{phase}"' if (plan and phase) else '--task "<task>"',
            "passes_str": "Pass 1",
            "fix_shas": "none",
            "pass_num": 2,
        }
    )


def _split_pr_state(raw_state: str) -> tuple[str, str]:
    if raw_state.startswith("gated:"):
        return ("gated", raw_state[len("gated:") :])
    return (raw_state, "")


def _pr_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`pr` (needs `git`): PR state, gate, and review passes from the branch's PR body."""
    if facts.get("dirty"):
        facts["pr_state"] = "none"
        facts["pr_gate"] = ""
        facts["pending_user_fix_verify"] = False
        facts["pr_update_mode"] = "replace_placeholder"
        return

    branch = facts["branch"]
    pr = inspect_pr(branch, cwd=top)
    if not opts.get("base") and pr.get("base"):
        base = pr["base"]
        facts["base"] = base
        facts["base_ref"] = _resolve_base_ref(top, base)
        facts["on_base_branch"] = bool(branch == base)
        facts["commits_ahead"] = _commits_ahead(top, facts.get("since") or base, branch)

    triage = pr.get("triage") or {"passes": [], "fix_shas": []}
    passes = triage.get("passes") or []
    fix_shas_list = triage.get("fix_shas") or []
    pr_state, pr_gate = _split_pr_state(pr["state"])
    gate_passes = int(pr.get("gate_passes") or 0)
    fix_count = max(len(fix_shas_list), sum(1 for p in passes if p.lower().startswith("fix")))
    pending_user_fix_verify = bool(
        pr_state == "gated"
        and pr_gate == "BLOCKED_BY_DEFECTS"
        and fix_count > 0
        and (fix_count >= gate_passes if gate_passes > 0 else bool(passes and passes[-1].lower().startswith("fix")))
    )
    facts.update(
        {
            "pr_state": pr_state,
            "pr_gate": pr_gate,
            "passes_str": ", ".join(passes) if passes else "Pass 1",
            "fix_shas": ",".join(fix_shas_list) if fix_shas_list else "none",
            "pass_num": max(
                2,
                (gate_passes + 1) if pending_user_fix_verify else (sum(1 for p in passes if p.startswith("Pass")) + 1),
            ),
            "pending_user_fix_verify": pending_user_fix_verify,
            "pr_update_mode": "comment_then_set" if pr_state == "gated" else "replace_placeholder",
        }
    )


def _plan_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`plan`: the active plan, its next phase, plan drift, and the phase or final PR state."""
    facts.update(_plan_state(top, opts))


def _plan_state(top: str, opts: dict[str, Any]) -> dict[str, Any]:
    cli = _cli_path()
    dirty = bool(run_git(["status", "--porcelain"], cwd=top).stdout.strip()) or os.path.lexists(
        os.path.join(top, ".probes")
    )
    facts: dict[str, Any] = {
        "cli": cli,
        "dirty": dirty,
        "plan_missing": False,
        "active_plan_count": 0,
        "active_plans": "",
        "active_plans_disp": "",
        "plan_file": "",
        "plan_slug": "",
        "plan_branch": "",
        "plan_state": "",
        "plan_state_line": "",
        "base_branch": "",
        "base_or_main": "main",
        "on_plan_branch": False,
        "phase": "",
        "phase_name": "",
        "phase_branch": "",
        "checked": 0,
        "total": 0,
        "drift": "",
        "drift_note": "",
        "pr_state": "none",
        "pr_gate": "",
        "pr_ci": "",
        "final_pr_state": "none",
    }
    if dirty:
        return facts

    plan = opts.get("plan", "")
    if not plan:
        active = list_active_plans(top)
        facts["active_plan_count"] = len(active)
        facts["active_plans"] = ",".join(active)
        facts["active_plans_disp"] = ", ".join(active)
        if len(active) > 1:
            return facts
        if active:
            plan = active[0]
        else:
            # A Completed plan is no longer active: on its plan branch (e.g. right after
            # finalize_plan), use it so a still-open final PR routes to `final_pr_open`.
            current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
            plan = plan_for_branch(top, current)
            if not plan:
                facts["plan_missing"] = True
                return facts

    info = parse_plan_info(top, plan)
    slug = info["slug"]
    plan_branch = f"feat/{slug}"
    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
    on_plan_branch = current == plan_branch

    facts.update(
        {
            "plan_file": info["plan"],
            "plan_slug": slug,
            "plan_branch": plan_branch,
            "plan_state": info["state"],
            "plan_state_line": info["line"],
            "base_branch": info["base_branch"],
            "base_or_main": info["base_branch"] or "main",
            "on_plan_branch": on_plan_branch,
            "checked": info["checked"],
            "total": info["total"],
        }
    )

    if info["state"] == "closed":
        # A completed plan with its final PR still open ends in `final_pr_open`, not `plan_closed`.
        final_state, _ = _split_pr_state(inspect_pr(plan_branch, cwd=top)["state"])
        facts["final_pr_state"] = final_state
        return facts

    if not on_plan_branch or info["state"] == "finishing":
        return facts

    phase = info["phase"]
    phase_branch = f"feat/{slug}-phase-{phase}"
    base_for_drift = info["base_branch"] or _default_base_branch(top, current)
    drift = ""
    if has_ref(f"origin/{base_for_drift}", top) or has_ref(base_for_drift, top):
        drifted = compute_drift(top, info["plan"], base_for_drift)
        if drifted:
            drift = "; ".join(drifted)

    pr = inspect_pr(phase_branch, cwd=top)
    pr_state, pr_gate = _split_pr_state(pr["state"])
    facts.update(
        {
            "phase": phase,
            "phase_name": info["phase_name"],
            "phase_branch": phase_branch,
            "drift": drift,
            "drift_note": f" (note related plan drift: {drift})" if drift else "",
            "pr_state": pr_state,
            "pr_gate": pr_gate,
            "pr_ci": pr.get("ci", ""),
        }
    )
    return facts


def _diff_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`diff`: what a review covers (base, diff command, workdir, untracked files) for `--target`."""
    diff = resolve_diff_target(top, opts.get("target", ""))
    facts.update({
        "cli": _cli_path(),
        "diff_base": diff["BASE"],
        "diff_cmd": diff["DIFF"],
        "workdir": diff["WORKDIR"],
        "untracked": ",".join(diff["UNTRACKED"]) if diff["UNTRACKED"] else "none",
        "note": diff.get("NOTE", ""),
        "pr": diff.get("PR", ""),
    })


_PROVIDERS: dict[str, Callable[[str, dict[str, Any], dict[str, Any]], None]] = {
    "git": _git_facts,
    "pr": _pr_facts,
    "plan": _plan_facts,
    "diff": _diff_facts,
}


def collect_facts(providers: tuple[str, ...], top: str, opts: dict[str, Any]) -> dict[str, Any]:
    """Compose live facts from requested capability providers without pulling unnecessary remote checks."""
    caps = list(dict.fromkeys(providers))
    if "pr" in caps and "git" not in caps:
        caps.insert(caps.index("pr"), "git")

    facts: dict[str, Any] = {
        "cli": _cli_path(),
        "has_delegate": bool(opts.get("has_delegate") or opts.get("reachable")),
    }
    for cap in caps:
        if cap == "none":
            continue
        collect = _PROVIDERS.get(cap)
        if collect is None:
            raise BsError(
                4,
                f"bs next: unknown facts provider '{cap}'",
                'set "facts" to capability names (none, git, pr, plan, diff)',
            )
        collect(top, opts, facts)
    facts.update(opts.get("extra_facts", {}))
    return facts
