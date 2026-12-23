"""Live fact providers for `bs next`: one collector per `"facts"` capability a workflow names."""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from bs_cli import state_cache
from bs_cli.git_ops import resolve_diff_target
from bs_cli.plan import compute_drift, list_active_plans, parse_plan_info, parse_plan_tasks, parse_plan_tasks_text, plan_for_branch
from bs_cli.review_state import inspect_pr
from bs_cli.roles import high_reviewer_route, parse_tier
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


def _parse_resume_wip(extra_facts: dict[str, Any]) -> str:
    """Validate `--fact resume_wip=...` and return '', 'auto', 'implementer', or 'fixer'."""
    if "resume_wip" not in extra_facts:
        return ""
    raw = extra_facts["resume_wip"]
    if raw in (False, "", None):
        return ""
    if raw is True:
        return "auto"
    if raw in ("implementer", "fixer"):
        return str(raw)
    raise BsError(
        2,
        f"bs next: invalid --fact resume_wip={raw!r} (expected true, false, implementer, or fixer)",
        "pass --fact resume_wip=true, --fact resume_wip=implementer, or --fact resume_wip=fixer",
    )


def _git_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`git`: branch, base, dirty tree, commits ahead, and whether HEAD passed a recorded gate."""
    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
    branch = opts.get("branch", "") or current
    base = opts.get("base", "") or _default_base_branch(top, current)
    plan = opts.get("plan", "")
    task_id = str(opts.get("extra_facts", {}).get("task_id", "") or opts.get("task_id", ""))
    since = str(opts.get("extra_facts", {}).get("since", "") or opts.get("since", ""))

    dirty = bool(run_git(["status", "--porcelain"], cwd=top).stdout.strip()) or os.path.lexists(
        os.path.join(top, ".probes")
    )
    resume_wip_mode = _parse_resume_wip(opts.get("extra_facts", {}))
    base_ref = _resolve_base_ref(top, base)
    diff_base = since or base_ref
    ahead = _commits_ahead(top, since or base, branch)
    head_full = run_git(["rev-parse", branch], cwd=top).stdout.strip() if has_ref(branch, top) else ""
    head_gated = bool(head_full and state_cache.is_head_gated(top, branch, head_full))

    extra_prompt_flags = ""
    if plan:
        extra_prompt_flags += f' --plan "{plan}"'
    if task_id:
        extra_prompt_flags += f' --task-id "{task_id}"'

    extra_facts = opts.get("extra_facts", {})
    final_review = bool(extra_facts.get("final_review"))
    fix_used = bool(extra_facts.get("fix_used"))
    facts.update(
        {
            "branch": branch,
            "base": base,
            "base_ref": base_ref,
            "diff_base": diff_base,
            "on_base_branch": bool(branch == base),
            "since": since,
            "dirty": dirty,
            "resume_wip_mode": resume_wip_mode,
            "prompt_resume_wip_flag": " --resume-wip" if (dirty and resume_wip_mode) else "",
            "commits_ahead": ahead,
            "head_full": head_full,
            "head_short": head_full[:7],
            "head_gated": head_gated,
            "final_review": final_review,
            "fix_used": fix_used,
            "mark_reviewed_cmd": "mark-final-reviewed" if final_review else "mark-reviewed",
            "plan": plan,
            "task_id": task_id,
            "extra_prompt_flags": extra_prompt_flags,
            "plan_flag": f' --plan "{plan}"' if plan else "",
            "pr_body_scope": f'--plan "{plan}"' if plan else '--task "<task>"',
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
    if facts.get("dirty") and (not facts.get("resume_wip_mode") or facts.get("on_base_branch")):
        facts["pr_state"] = "none"
        facts["pr_gate"] = ""
        facts["pr_gate_note"] = ""
        facts["pending_user_fix_verify"] = False
        facts["pr_update_mode"] = "replace_placeholder"
        return

    branch = facts["branch"]
    pr = inspect_pr(branch, cwd=top)
    if not opts.get("base") and pr.get("base"):
        base = pr["base"]
        facts["base"] = base
        facts["base_ref"] = _resolve_base_ref(top, base)
        facts["diff_base"] = facts.get("since") or facts["base_ref"]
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
            "pr_gate_note": f":{pr_gate}" if pr_gate else "",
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


def _legacy_phase_branches(top: str, slug: str) -> list[str]:
    """Return sorted local/remote `feat/<slug>-phase-*` refs with commits not yet merged into HEAD."""
    res = run_git(
        [
            "for-each-ref",
            "--format=%(refname:short)",
            f"refs/heads/feat/{slug}-phase-*",
            f"refs/remotes/origin/feat/{slug}-phase-*",
        ],
        cwd=top,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    unmerged: list[str] = []
    for ref in sorted({ln.strip() for ln in res.stdout.splitlines() if ln.strip()}):
        anc = run_git(["merge-base", "--is-ancestor", ref, "HEAD"], cwd=top)
        if anc.returncode != 0:
            unmerged.append(ref)
    return unmerged


def _is_ancestor(top: str, ref_a: str, ref_b: str) -> bool:
    return bool(ref_a and ref_b and has_ref(ref_b, top) and run_git(["merge-base", "--is-ancestor", ref_a, ref_b], cwd=top).returncode == 0)


def _advance_past_base_merges(
    top: str, start_sha: str, base_branch: str, base_ref: str, slug: str, head_full: str
) -> str:
    """Advance `start_sha` along first-parent history past leading plan-header commits and base-branch sync merges."""
    if not start_sha or start_sha == head_full:
        return start_sha
    commits = [
        c
        for c in run_git(["rev-list", "--first-parent", "--reverse", f"{start_sha}..{head_full}"], cwd=top).stdout.splitlines()
        if c
    ]
    base_refs = [r for r in dict.fromkeys((base_ref, base_branch)) if r and has_ref(r, top)]
    header_subj = f"docs({slug}): start plan"
    cur = start_sha
    for sha in commits:
        info_line = run_git(["show", "-s", "--format=%P%n%s", sha], cwd=top).stdout.splitlines()
        parents = info_line[0].split() if info_line else []
        subj = info_line[1].strip() if len(info_line) > 1 else ""
        if subj == header_subj:
            cur = sha
            continue
        if any(_is_ancestor(top, sha, br) for br in base_refs):
            cur = sha
            continue
        if len(parents) == 2 and any(_is_ancestor(top, parents[1], br) for br in base_refs):
            cur = sha
            continue
        break
    return cur


def _unreviewed_base(top: str, plan_branch: str, base_branch: str, base_ref: str, slug: str, head_full: str) -> str:
    """Return the commit SHA up to which `plan_branch` has been reviewed (or plan-branch start).

    Advances past merged legacy phase PR commits (`Merge pull request #N from <owner>/feat/<slug>-phase-...`)
    so branches transitioning from phase PRs do not rewind to Task 1, and past leading plan-header
    commits (`docs(<slug>): start plan`) and base-branch sync merges so `finalize_plan`'s
    `git merge origin/<base>` never sends base changes into task review.
    """
    reviewed = ""
    ckpt = state_cache.read_checkpoint(top, plan_branch)
    if ckpt:
        rev = str(ckpt.get("reviewed_head") or "")
        if rev and has_ref(rev, top) and _is_ancestor(top, rev, head_full):
            reviewed = rev
    if not reviewed:
        if not has_ref(base_ref, top):
            return head_full
        mb = run_git(["merge-base", base_ref, head_full], cwd=top).stdout.strip()
        if not mb or mb == head_full:
            return head_full
        reviewed = mb

    if reviewed == head_full:
        return head_full

    commits = [
        c
        for c in run_git(["rev-list", "--first-parent", "--reverse", f"{reviewed}..{head_full}"], cwd=top).stdout.splitlines()
        if c
    ]
    phase_pr_re = re.compile(rf"^Merge pull request #\d+ from [^/\s]+/feat/{re.escape(slug)}-phase-\S+")
    for sha in commits:
        info_line = run_git(["show", "-s", "--format=%P%n%s", sha], cwd=top).stdout.splitlines()
        parents = info_line[0].split() if info_line else []
        subj = info_line[1].strip() if len(info_line) > 1 else ""
        if len(parents) == 2 and phase_pr_re.match(subj):
            reviewed = sha

    return _advance_past_base_merges(top, reviewed, base_branch, base_ref, slug, head_full)


def _task_checked_since(top: str, plan_rel: str, since_sha: str) -> dict[str, Any] | None:
    """Find the first task ticked in `since_sha..HEAD` in `plan_rel`, or None."""
    abs_path = os.path.join(top, plan_rel)
    if not os.path.isfile(abs_path):
        return None
    after = parse_plan_tasks(abs_path)
    old_res = run_git(["show", f"{since_sha}:{plan_rel}"], cwd=top)
    if old_res.returncode != 0:
        return None
    before = parse_plan_tasks_text(old_res.stdout)
    before_unchecked = {(t["id"], t["line"]) for t in before if not t["checked"]}
    for idx, t in enumerate(after):
        if not t["checked"]:
            continue
        if (t["id"], t["line"]) in before_unchecked:
            return t
        if idx < len(before) and before[idx]["id"] == t["id"] and not before[idx]["checked"]:
            return t
    return None


def _plan_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
    """`plan`: the active plan, its next unchecked or unreviewed task, plan drift, and the final PR state."""
    facts.update(_plan_state(top, opts))


def _plan_state(top: str, opts: dict[str, Any]) -> dict[str, Any]:
    cli = _cli_path()
    dirty = bool(run_git(["status", "--porcelain"], cwd=top).stdout.strip()) or os.path.lexists(
        os.path.join(top, ".probes")
    )
    resume_wip_mode = _parse_resume_wip(opts.get("extra_facts", {}))
    resume_wip_val = "true" if resume_wip_mode == "auto" else resume_wip_mode
    tier = parse_tier(opts.get("tier", ""))
    high_reviewer = high_reviewer_route()
    facts: dict[str, Any] = {
        "cli": cli,
        "dirty": dirty,
        "resume_wip_mode": resume_wip_mode,
        "exec_resume_wip_flag": f" --fact resume_wip={resume_wip_val}" if (dirty and resume_wip_val) else "",
        "tier": tier,
        "tier_flag": " --tier high" if tier == "high" else "",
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
        "task_id": "",
        "task_id_flag": "",
        "task_title": "",
        "task_line": "",
        "task_since": "",
        "task_since_short": "",
        "unreviewed": False,
        "final_review_needed": False,
        "final_review_dirty": False,
        "final_reviewer": high_reviewer if tier == "low" else "",
        "task_blocked": False,
        "task_blocked_reason": "",
        "legacy_phase_branches": "",
        "checked": 0,
        "total": 0,
        "drift": "",
        "drift_note": "",
        "final_pr_state": "none",
    }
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
        if not dirty:
            final_state, _ = _split_pr_state(inspect_pr(plan_branch, cwd=top)["state"])
            facts["final_pr_state"] = final_state
        return facts

    if not on_plan_branch or (dirty and not resume_wip_mode):
        return facts

    head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
    base_for_drift = info["base_branch"] or _default_base_branch(top, current)
    base_ref = _resolve_base_ref(top, base_for_drift)

    legacy = _legacy_phase_branches(top, slug)
    reviewed_head = _unreviewed_base(top, plan_branch, base_for_drift, base_ref, slug, head_full)
    unreviewed = bool(reviewed_head and head_full and reviewed_head != head_full)
    ckpt = state_cache.read_checkpoint(top, plan_branch) or {}
    final_reviewed_head = str(ckpt.get("final_reviewed_head") or "")
    blocked_head = str(ckpt.get("blocked_head") or "")

    task_since = reviewed_head if unreviewed else head_full
    resumed = _task_checked_since(top, info["plan"], task_since) if (unreviewed or (dirty and not info["task_id"])) else None
    final_enabled = bool(tier == "low" and high_reviewer)
    branch_commits_ahead = _commits_ahead(top, base_for_drift, plan_branch)
    final_reviewed_effective = ""
    if final_reviewed_head and has_ref(final_reviewed_head, top) and _is_ancestor(top, final_reviewed_head, head_full):
        final_reviewed_effective = _advance_past_base_merges(
            top, final_reviewed_head, base_for_drift, base_ref, slug, head_full
        )
    unreviewed_task = bool(unreviewed and (not final_enabled or info["state"] != "finishing" or resumed))
    final_review_needed = bool(
        final_enabled
        and info["state"] == "finishing"
        and branch_commits_ahead > 0
        and head_full
        and final_reviewed_effective != head_full
        and not unreviewed_task
    )
    final_review_dirty = bool(dirty and final_review_needed)
    task_blocked = bool((unreviewed or final_review_needed) and blocked_head and blocked_head == head_full)
    task_blocked_reason = str(ckpt.get("blocked_reason") or "BLOCKED_BY_DEFECTS") if task_blocked else ""

    if final_review_needed:
        task_id, task_title, task_line = "", "", "end-of-plan final review"
    elif unreviewed or (dirty and not info["task_id"]):
        if resumed:
            task_id, task_title, task_line = resumed["id"], resumed["title"], resumed["line"]
        elif info["task_id"]:
            task_id, task_title, task_line = info["task_id"], info["task_title"], info["task_line"]
        else:
            task_id, task_title, task_line = "", "", "unreviewed commits"
    else:
        task_id, task_title, task_line = info["task_id"], info["task_title"], info["task_line"]

    drift = ""
    if info["state"] == "open" and (has_ref(f"origin/{base_for_drift}", top) or has_ref(base_for_drift, top)):
        drifted = compute_drift(top, info["plan"], base_for_drift)
        if drifted:
            drift = "; ".join(drifted)

    facts.update(
        {
            "task_id": task_id,
            "task_id_flag": f' --task-id "{task_id}"' if task_id else "",
            "task_title": task_title,
            "task_line": task_line,
            "task_since": task_since,
            "task_since_short": task_since[:7],
            "unreviewed": unreviewed_task,
            "final_review_needed": final_review_needed,
            "final_review_dirty": final_review_dirty,
            "task_blocked": task_blocked,
            "task_blocked_reason": task_blocked_reason,
            "legacy_phase_branches": ", ".join(legacy),
            "drift": drift,
            "drift_note": f" (note related plan drift: {drift})" if drift else "",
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
