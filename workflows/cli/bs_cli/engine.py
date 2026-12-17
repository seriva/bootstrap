"""Data-driven state-machine evaluator (`bs next --workflow <name>`)."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli import state_cache
from bs_cli.git_ops import resolve_diff_target
from bs_cli.plan import compute_drift, list_active_plans, parse_plan_info, plan_for_branch
from bs_cli.pr import inspect_pr
from bs_cli.roles import resolve_role_spec
from bs_cli.schema import VALID_FACT_PROVIDERS, WorkflowSpec, load_workflow, resolve_all_rules, validate_workflow
from bs_cli.util import BsError, has_ref, load_paths, print_json, repo_root, run_git

_NEXT_USAGE = """\
Usage: bs next [--workflow <name>] [--schema <path>] [--fact <key=val>]... [options]
Options:
  --workflow <name>          Workflow name (in workflows/flows/ or repo .bootstrap/flows/)
  --schema <path>            Custom workflow JSON file overriding the named schema
  --fact <key=val>           Inject or override a fact (true/false/int/string; repeatable)
  --host <provider>          Host provider (claude|agy|codex|pi|host)
  --host-model <model>       Active session model
  --reachable <csv>          Providers reachable via delegate_task (implies --has-delegate)
  --has-delegate             delegate_task is available
  --pairing                  Enable cross-provider pairing
  --implementer <provider>   Explicit implementer provider
  --reviewer <provider>      Explicit reviewer provider
  --implementer-model <m>    Explicit implementer model
  --reviewer-model <m>       Explicit reviewer model
  --branch <name>            Working branch for git/pr facts (default: current branch)
  --base <branch>            Base branch for git/pr facts (default: PR base or origin default)
  --since <rev>              Starting commit for git commits_ahead count
  --plan <plan-file>         Plan file for plan/git facts
  --phase <N>                Phase number for git facts
  --target <target>          Diff target (branch, range, #N, or PR URL) for diff facts
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_NEXT_USAGE_ACT = "fix the call (bs next [--workflow <name>] [--schema <path>] ...), then retry"
_SINGLE_VAR_RE = re.compile(r"^\{([A-Za-z0-9_]+)\}$")
_VAR_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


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


# ---------------------------------------------------------------------------
# Generic JSON schema predicate & state-machine evaluator
# ---------------------------------------------------------------------------


def match_when(when: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Evaluate a declarative `when` predicate dict against collected live facts."""
    for key, expected in when.items():
        actual = facts.get(key)
        if isinstance(expected, dict):
            for op, arg in expected.items():
                if op == "present":
                    is_present = key in facts and actual not in (None, "")
                    if is_present != bool(arg):
                        return False
                elif op == "in":
                    if actual not in arg:
                        return False
                elif op == "startswith":
                    if not isinstance(actual, str) or not actual.startswith(str(arg)):
                        return False
                elif op == "eq":
                    if actual != arg:
                        return False
                elif op == "ne":
                    if actual == arg:
                        return False
                elif op in ("gt", "gte", "lt", "lte"):
                    if not isinstance(actual, (int, float)) or isinstance(actual, bool):
                        return False
                    if op == "gt" and not (actual > arg):
                        return False
                    if op == "gte" and not (actual >= arg):
                        return False
                    if op == "lt" and not (actual < arg):
                        return False
                    if op == "lte" and not (actual <= arg):
                        return False
                else:
                    return False
        else:
            if actual != expected:
                return False
    return True


def _render_value(template: Any, ctx: dict[str, Any]) -> Any:
    """Render a template string against ctx, preserving native int/bool for pure `{fact}` references."""
    if not isinstance(template, str):
        return template
    single = _SINGLE_VAR_RE.match(template)
    if single:
        return ctx.get(single.group(1), "")
    return _VAR_RE.sub(lambda m: str(ctx.get(m.group(1), "")), template)


def evaluate_workflow(
    wf: WorkflowSpec,
    facts: dict[str, Any],
    opts: dict[str, Any],
    flows_dir: str = "",
    repo_dir: str = "",
) -> dict[str, Any]:
    """Walk `wf` from `wf.start_state` using `facts` until reaching the active step."""
    ctx = dict(facts)
    extra_out: dict[str, Any] = {}
    routed_out: dict[str, str] = {}
    cur = wf.start_state
    seen: set[tuple[str, bool]] = set()
    routed_for_state = False

    while True:
        key = (cur, routed_for_state)
        if key in seen:
            raise BsError(4, f"bs next: cycle detected in workflow '{wf.name}' at state '{cur}'", "fix the workflow schema")
        seen.add(key)

        st = wf.states[cur]
        matched = None
        for tr in st.transitions:
            if tr.when is not None and match_when(tr.when, ctx):
                matched = tr
                break

        if matched is not None:
            for k, v in matched.set_values.items():
                rv = _render_value(v, ctx)
                ctx[k] = rv
                if k.isupper():
                    extra_out[k] = rv
            ctx.pop("role_via", None)
            cur = matched.target
            routed_out = {}
            routed_for_state = False
            continue

        if st.action == "dispatch" and opts.get("host") and not routed_for_state:
            role_for_route = str(ctx.get(st.role_fact) if st.role_fact else (st.route_role or st.role or ""))
            routed = resolve_role_spec(
                host=opts.get("host", ""),
                role=role_for_route,
                host_model=opts.get("host_model", ""),
                pairing=bool(opts.get("pairing")),
                implementer_flag=opts.get("implementer", ""),
                reviewer_flag=opts.get("reviewer", ""),
                implementer_model=opts.get("implementer_model", ""),
                reviewer_model=opts.get("reviewer_model", ""),
                has_delegate=bool(opts.get("has_delegate")),
                reachable_csv=opts.get("reachable", ""),
            )
            ctx["role_via"] = routed["VIA"]
            routed_out = dict(routed)
            routed_for_state = True
            continue

        if st.action == "evaluate":
            raise BsError(
                4,
                f"bs next: workflow '{wf.name}' stuck in evaluate state '{cur}' with no matching transition",
                "fix the workflow schema transitions",
            )
        break

    st = wf.states[cur]
    out: dict[str, Any] = {"WORKFLOW": wf.name}
    for k, tpl in {**wf.emit, **st.emit}.items():
        out[k] = _render_value(tpl, ctx)
    for k, tpl in {**wf.emit_optional, **st.emit_optional}.items():
        val = _render_value(tpl, ctx)
        if val not in (None, ""):
            out[k] = val
    out.update(extra_out)
    out["STATE"] = st.name
    out["ACTION"] = st.action
    if st.verify:
        out["VERIFY"] = st.verify
    if st.role:
        out["ROLE"] = str(ctx.get(st.role_fact) if st.role_fact else st.role)
    out.update(routed_out)

    if st.next_cmd:
        nc = str(_render_value(st.next_cmd, ctx))
        out["NEXT_CMD"] = nc
        ctx["next_cmd"] = nc
    raw_rules = resolve_all_rules(wf, st, flows_dir=flows_dir, repo_dir=repo_dir)
    rules = [str(_render_value(r, ctx)) for r in raw_rules]
    if rules:
        out["RULES"] = rules
    out["next"] = str(_render_value(st.next_template, ctx))
    return out


# ---------------------------------------------------------------------------
# Thin live-fact collectors (zero workflow branching)
# ---------------------------------------------------------------------------


def _resolve_base_ref(top: str, base: str) -> str:
    if has_ref(f"origin/{base}", top):
        return f"origin/{base}"
    if has_ref(base, top):
        return base
    return f"origin/{base}"


def _collect_git_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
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


def _collect_pr_facts(top: str, opts: dict[str, Any], facts: dict[str, Any]) -> None:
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


def _collect_exec_facts(top: str, opts: dict[str, Any]) -> dict[str, Any]:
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


def _collect_review_facts(top: str, opts: dict[str, Any]) -> dict[str, Any]:
    diff = resolve_diff_target(top, opts.get("target", ""))
    return {
        "cli": _cli_path(),
        "diff_base": diff["BASE"],
        "diff_cmd": diff["DIFF"],
        "workdir": diff["WORKDIR"],
        "untracked": ",".join(diff["UNTRACKED"]) if diff["UNTRACKED"] else "none",
        "note": diff.get("NOTE", ""),
        "pr": diff.get("PR", ""),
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
        if cap == "git":
            _collect_git_facts(top, opts, facts)
        elif cap == "pr":
            _collect_pr_facts(top, opts, facts)
        elif cap == "plan":
            facts.update(_collect_exec_facts(top, opts))
        elif cap == "diff":
            facts.update(_collect_review_facts(top, opts))
        else:
            raise BsError(
                4,
                f"bs next: unknown facts provider '{cap}'",
                'set "facts" to capability names (none, git, pr, plan, diff)',
            )
    facts.update(opts.get("extra_facts", {}))
    return facts


def _parse_fact_value(raw: str) -> Any:
    if raw == "true":
        return True
    if raw == "false":
        return False
    if re.fullmatch(r"-?[0-9]+", raw):
        return int(raw)
    return raw


def cmd_next(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)

    opts: dict[str, Any] = {"extra_facts": {}}
    val_flags = {
        "--workflow": "workflow",
        "--schema": "schema",
        "--host": "host",
        "--host-model": "host_model",
        "--reachable": "reachable",
        "--implementer": "implementer",
        "--reviewer": "reviewer",
        "--implementer-model": "implementer_model",
        "--reviewer-model": "reviewer_model",
        "--branch": "branch",
        "--base": "base",
        "--since": "since",
        "--plan": "plan",
        "--phase": "phase",
        "--target": "target",
    }
    bool_flags = {
        "--has-delegate": "has_delegate",
        "--pairing": "pairing",
    }

    i = 0
    while i < len(args):
        arg = args[i]
        if arg in val_flags:
            if i + 1 >= len(args):
                raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)
            opts[val_flags[arg]] = args[i + 1]
            i += 2
        elif arg == "--fact":
            if i + 1 >= len(args) or "=" not in args[i + 1]:
                raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)
            k, v = args[i + 1].split("=", 1)
            if not k:
                raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)
            opts["extra_facts"][k] = _parse_fact_value(v)
            i += 2
        elif arg in bool_flags:
            opts[bool_flags[arg]] = True
            i += 1
        elif arg in ("-h", "--help"):
            raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)
        else:
            raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)

    wf_name = opts.get("workflow", "")
    schema_path = opts.get("schema", "")
    if not wf_name and not schema_path:
        raise BsError(2, _NEXT_USAGE, _NEXT_USAGE_ACT)

    paths = load_paths()
    top = repo_root(prefix="bs next", next_action="run `bs next` inside TARGET_REPO")
    wf = load_workflow(wf_name, schema_path=schema_path, repo_dir=top)
    flows_dir = str(paths.get("flows_dir", ""))
    if schema_path or (wf_name and os.path.isfile(os.path.join(top, ".bootstrap", "flows", wf_name, "workflow.json"))):
        errors = validate_workflow(wf, paths.get("docs", {}), repo_dir=top, flows_dir=flows_dir)
        if errors:
            raise BsError(
                4,
                "bs next: invalid custom schema:\n" + "\n".join(f"  - {e}" for e in errors),
                "fix the custom workflow schema and retry",
            )

    for fp in wf.facts:
        if fp not in VALID_FACT_PROVIDERS:
            raise BsError(
                4,
                f"bs next: workflow '{wf.name}' references unknown facts provider '{fp}'",
                'set "facts" to capability names (none, git, pr, plan, diff)',
            )
    facts = collect_facts(wf.facts, top, opts)

    result = evaluate_workflow(wf, facts, opts, flows_dir=flows_dir, repo_dir=top)

    if json_mode:
        print_json(result)
    else:
        lines: list[str] = []
        for k, v in result.items():
            if k == "next":
                continue
            if k == "RULES" and isinstance(v, list):
                for rule in v:
                    lines.append(f"RULE {rule}")
            else:
                lines.append(f"{k}={v}")
        lines.append(f"next: {result['next']}")
        print("\n".join(lines))
    return 0
