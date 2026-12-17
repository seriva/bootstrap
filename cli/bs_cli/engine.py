"""Data-driven state-machine evaluator (`bs next --workflow <name>`)."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli.facts import collect_facts
from bs_cli.roles import resolve_role_spec
from bs_cli.schema import VALID_FACT_PROVIDERS, WorkflowSpec, load_workflow, resolve_all_rules, validate_workflow
from bs_cli.util import BsError, BsParser, load_paths, print_json, repo_root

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

    parser = BsParser(_NEXT_USAGE, _NEXT_USAGE_ACT)
    for flag, key in val_flags.items():
        parser.add_argument(flag, dest=key)
    for flag, key in bool_flags.items():
        parser.add_argument(flag, dest=key, action="store_true", default=None)
    parser.add_argument("--fact", dest="facts", action="append", default=[])
    parsed, _ = parser.parse(args)
    opts.update({k: v for k, v in vars(parsed).items() if k != "facts" and v is not None})
    for fact in parsed.facts:
        k, sep, v = fact.partition("=")
        if not sep or not k:
            parser.error("")
        opts["extra_facts"][k] = _parse_fact_value(v)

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
