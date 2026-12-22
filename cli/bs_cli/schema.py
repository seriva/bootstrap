"""Declarative JSON workflow schema loader, validator, and exporter (`bs schema`)."""

from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from bs_cli.util import BsError, BsParser, load_paths, print_json, run_git

ROLE_DOCS: dict[str, str] = {
    "implementer": "role-implementer",
    "fixer": "role-defect-fixer",
    "reviewer": "role-reviewer",
    "verifier": "role-verifier",
}

VALID_ACTIONS = {"evaluate", "dispatch", "run_command", "run_workflow", "run_inline", "ask_user", "stop"}
VALID_WHEN_OPS = {"in", "startswith", "gt", "gte", "lt", "lte", "eq", "ne", "present"}
VALID_FACT_PROVIDERS = {"none", "git", "pr", "plan", "diff"}
VALID_VERIFY_MODES = {"", "writer", "readonly"}
RENAMED_WORKFLOWS: dict[str, str] = {"loop": "pr", "local-loop": "local"}
# Output keys `bs next` writes itself (step metadata and role routing); a workflow that emitted
# one would be silently overwritten, so emit/emit_optional/uppercase `set` keys must avoid them.
RESERVED_OUTPUT_KEYS = {
    "WORKFLOW", "STATE", "ACTION", "VERIFY", "ROLE", "NEXT_CMD",
    "PROVIDER", "VIA", "MODEL", "EFFORT", "ON_UNAVAILABLE", "NOTE",
}


@dataclass(frozen=True)
class TransitionSpec:
    trigger: str
    target: str
    guard: str = ""
    when: dict[str, Any] | None = None
    set_values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StateSpec:
    name: str
    description: str
    action: str
    role: str | None = None
    role_fact: str = ""
    route_role: str = ""
    terminal: bool = False
    emit: dict[str, str] = field(default_factory=dict)
    emit_optional: dict[str, str] = field(default_factory=dict)
    next_cmd: str = ""
    next_template: str = ""
    verify: str = ""
    rules: tuple[str, ...] = field(default_factory=tuple)
    rules_ref: tuple[str, ...] = field(default_factory=tuple)
    transitions: tuple[TransitionSpec, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class WorkflowSpec:
    schema_version: int
    name: str
    start_state: str
    states: dict[str, StateSpec]
    facts: tuple[str, ...] = field(default_factory=tuple)
    rules: tuple[str, ...] = field(default_factory=tuple)
    rules_ref: tuple[str, ...] = field(default_factory=tuple)
    emit: dict[str, str] = field(default_factory=dict)
    emit_optional: dict[str, str] = field(default_factory=dict)
    source_dir: str = ""


def _schema_error(msg: str) -> BsError:
    return BsError(
        4,
        msg,
        "fix the workflow schema definitions or missing role docs above, then re-run `bs schema --validate`",
    )


def resolve_role_doc_key(role: str, docs_map: dict[str, str]) -> str | None:
    """Resolve a role name to a doc key in `docs_map` (built-in or `role-<name>` convention)."""
    if role in ROLE_DOCS:
        return ROLE_DOCS[role]
    conv = f"role-{role}"
    if conv in docs_map:
        return conv
    return None


def resolve_role_doc(role: str, docs_map: dict[str, str], repo_dir: str = "") -> str | None:
    """Resolve a role brief path from `<repo>/.bootstrap/roles/` or installed shared docs."""
    if repo_dir:
        for cand_name in (f"role-{role}.md", f"{role}.md"):
            cand = os.path.join(repo_dir, ".bootstrap", "roles", cand_name)
            if os.path.isfile(cand):
                return cand
    doc_key = resolve_role_doc_key(role, docs_map)
    if doc_key:
        doc_path = docs_map.get(doc_key)
        if doc_path and os.path.isfile(doc_path):
            return doc_path
    return None


def load_workflow_file(path: str) -> WorkflowSpec:
    """Parse one declarative JSON workflow schema file into a WorkflowSpec."""
    if not os.path.isfile(path):
        raise BsError(2, f"bs schema: file not found: {path}", "provide an existing workflow schema JSON file")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:
        raise _schema_error(f"bs schema: invalid JSON in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise _schema_error(f"bs schema: {path} root must be a JSON object")
    version = raw.get("schema_version")
    name = raw.get("name")
    start_state = raw.get("start_state")
    raw_states = raw.get("states")
    if version != 1 or not isinstance(name, str) or not name or not isinstance(start_state, str) or not isinstance(raw_states, dict):
        raise _schema_error(f"bs schema: {path} must define schema_version=1, name, start_state, and states")
    facts_provider = _parse_facts(raw.get("facts", "none"), name)
    wf_rules = _parse_rules(raw.get("rules"), name)
    wf_rules_ref = _parse_rules_ref(raw.get("rules_ref"), name)
    wf_emit = raw.get("emit", {})
    wf_emit_opt = raw.get("emit_optional", {})
    if not isinstance(wf_emit, dict) or not isinstance(wf_emit_opt, dict):
        raise _schema_error(f"bs schema: {name} emit/emit_optional must be objects")

    states: dict[str, StateSpec] = {}
    for st_name, st_raw in raw_states.items():
        if not isinstance(st_raw, dict):
            raise _schema_error(f"bs schema: {name}.{st_name} must be an object")
        transitions_raw = st_raw.get("transitions", [])
        if not isinstance(transitions_raw, list):
            raise _schema_error(f"bs schema: {name}.{st_name}.transitions must be a list")

        transitions: list[TransitionSpec] = []
        for idx, tr_raw in enumerate(transitions_raw):
            if not isinstance(tr_raw, dict) or not isinstance(tr_raw.get("trigger"), str) or not isinstance(tr_raw.get("target"), str):
                raise _schema_error(f"bs schema: {name}.{st_name}.transitions[{idx}] requires trigger and target strings")
            when_val = tr_raw.get("when")
            if when_val is not None and not isinstance(when_val, dict):
                raise _schema_error(f"bs schema: {name}.{st_name}.transitions[{idx}].when must be an object")
            set_val = tr_raw.get("set", {})
            if not isinstance(set_val, dict):
                raise _schema_error(f"bs schema: {name}.{st_name}.transitions[{idx}].set must be an object")
            transitions.append(
                TransitionSpec(
                    trigger=tr_raw["trigger"],
                    target=tr_raw["target"],
                    guard=str(tr_raw.get("guard", "")),
                    when=when_val,
                    set_values=set_val,
                )
            )

        emit_val = st_raw.get("emit", {})
        emit_opt_val = st_raw.get("emit_optional", {})
        if not isinstance(emit_val, dict) or not isinstance(emit_opt_val, dict):
            raise _schema_error(f"bs schema: {name}.{st_name} emit/emit_optional must be objects")
        st_rules = _parse_rules(st_raw.get("rules"), f"{name}.{st_name}")
        st_rules_ref = _parse_rules_ref(st_raw.get("rules_ref"), f"{name}.{st_name}")

        states[st_name] = StateSpec(
            name=st_name,
            description=str(st_raw.get("description", "")),
            action=str(st_raw.get("action", "")),
            role=st_raw.get("role"),
            role_fact=str(st_raw.get("role_fact", "")),
            route_role=str(st_raw.get("route_role", "")),
            terminal=bool(st_raw.get("terminal", False)),
            emit={str(k): str(v) for k, v in emit_val.items()},
            emit_optional={str(k): str(v) for k, v in emit_opt_val.items()},
            next_cmd=str(st_raw.get("next_cmd", "")),
            next_template=str(st_raw.get("next", "")),
            verify=str(st_raw.get("verify", "")),
            rules=st_rules,
            rules_ref=st_rules_ref,
            transitions=tuple(transitions),
        )

    return WorkflowSpec(
        schema_version=version,
        name=name,
        start_state=start_state,
        states=states,
        facts=facts_provider,
        rules=wf_rules,
        rules_ref=wf_rules_ref,
        emit={str(k): str(v) for k, v in wf_emit.items()},
        emit_optional={str(k): str(v) for k, v in wf_emit_opt.items()},
        source_dir=os.path.dirname(os.path.realpath(path)),
    )


def _parse_facts(raw_val: Any, context: str) -> tuple[str, ...]:
    if isinstance(raw_val, str) and raw_val.strip():
        return (raw_val.strip(),)
    if isinstance(raw_val, list) and raw_val and all(isinstance(item, str) and item.strip() for item in raw_val):
        return tuple(item.strip() for item in raw_val)
    raise _schema_error(f"bs schema: {context} 'facts' must be a non-empty string or list of non-empty strings")


def _parse_rules(raw_val: Any, context: str) -> tuple[str, ...]:
    if raw_val is None:
        return ()
    if not isinstance(raw_val, list) or any(not isinstance(item, str) or not item.strip() for item in raw_val):
        raise _schema_error(f"bs schema: {context}.rules must be a list of non-empty strings")
    return tuple(item.strip() for item in raw_val)


def _parse_rules_ref(raw_val: Any, context: str) -> tuple[str, ...]:
    if raw_val is None:
        return ()
    if isinstance(raw_val, str) and raw_val.strip():
        return (raw_val.strip(),)
    if isinstance(raw_val, list) and raw_val and all(isinstance(item, str) and item.strip() for item in raw_val):
        return tuple(item.strip() for item in raw_val)
    raise _schema_error(f"bs schema: {context}.rules_ref must be a non-empty string or non-empty list of strings")


def _split_rules_ref(ref: str, context: str) -> tuple[str, str]:
    file_part, _, section = ref.partition("#")
    file_part = file_part.strip()
    section = section.strip()
    norm = os.path.normpath(file_part) if file_part else ""
    if not file_part or os.path.isabs(file_part) or norm in ("", ".") or norm.startswith(".."):
        raise _schema_error(f"bs schema: {context}.rules_ref '{ref}' must reference a relative markdown file")
    return file_part, section


def _heading_matches(heading: str, section: str) -> bool:
    clean = re.sub(r"\s+#+\s*$", "", heading.strip())
    if clean.lower() == section.lower():
        return True
    slug_h = re.sub(r"[^a-z0-9]+", "-", clean.lower()).strip("-")
    slug_s = re.sub(r"[^a-z0-9]+", "-", section.lower()).strip("-")
    return bool(slug_h and slug_h == slug_s)


def _default_flows_dir(paths: dict[str, Any] | None = None) -> str:
    loaded = paths if paths is not None else load_paths()
    if loaded.get("flows_dir"):
        return str(loaded["flows_dir"])
    return str(load_paths().get("flows_dir", ""))


def resolve_rules_file(
    file_part: str,
    flow_dir: str = "",
    flows_dir: str = "",
    repo_dir: str = "",
    wf_name: str = "",
) -> str:
    """Resolve a rules Markdown file from the flow's own dir, repo `.bootstrap/flows/<name>/`, or `flows_dir`."""
    if flow_dir:
        cand = os.path.join(flow_dir, file_part)
        if os.path.isfile(cand):
            return cand
    if repo_dir and wf_name:
        cand = os.path.join(repo_dir, ".bootstrap", "flows", wf_name, file_part)
        if os.path.isfile(cand):
            return cand
    fdir = flows_dir or _default_flows_dir()
    if fdir:
        if wf_name:
            cand = os.path.join(fdir, wf_name, file_part)
            if os.path.isfile(cand):
                return cand
        cand = os.path.join(fdir, file_part)
        if os.path.isfile(cand):
            return cand
    raise _schema_error(
        f"bs schema: rules file not found: '{file_part}' "
        f"(expected beside workflow.json, under .bootstrap/flows/{wf_name or '<name>'}/, or in {fdir or '<flows_dir>'})"
    )


def _extract_markdown_section_lines(text: str, section: str, ref: str, path: str, context: str) -> list[str]:
    """Return non-heading body lines for `#section` (or the whole file when section is empty)."""
    lines = text.splitlines()
    if not section:
        body: list[str] = []
        in_fence = False
        in_comment = False
        for line in lines:
            stripped = line.strip()
            if in_comment:
                if "-->" in line:
                    in_comment = False
                continue
            if stripped.startswith("<!--"):
                if "-->" not in line[line.find("<!--") + 4 :]:
                    in_comment = True
                continue
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if not in_fence and re.match(r"^#{1,6}\s+", line):
                continue
            body.append(line)
        return body

    captured: list[str] = []
    target_level = 0
    found = False
    in_fence = False
    in_comment = False
    for line in lines:
        stripped = line.strip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if stripped.startswith("<!--"):
            if "-->" not in line[line.find("<!--") + 4 :]:
                in_comment = True
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            if found:
                captured.append(line)
            continue
        if not in_fence:
            m = re.match(r"^(#{1,6})\s+(.*)$", line)
            if m:
                lvl = len(m.group(1))
                title = m.group(2)
                if not found and _heading_matches(title, section):
                    found = True
                    target_level = lvl
                    continue
                if found and lvl <= target_level:
                    break
        if found:
            captured.append(line)
    if not found:
        raise _schema_error(f"bs schema: {context} rules_ref '{ref}' section '#{section}' not found in {path}")
    return captured


def _parse_bullet_rules(body_lines: list[str]) -> tuple[str, ...]:
    rules: list[list[str]] = []
    base_indent: int | None = None
    in_fence = False
    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not stripped:
            continue
        m = re.match(r"^(\s*)(?:[-*]|\d+\.)\s+(.*)$", line)
        if m:
            indent = len(m.group(1))
            text = m.group(2).strip()
            if base_indent is None or indent <= base_indent:
                base_indent = indent
                if text:
                    rules.append([text])
            elif rules and text:
                rules[-1].append(text)
            continue
        if rules and re.match(r"^\s+\S", line):
            rules[-1].append(stripped)
    return tuple(" ".join(parts) for parts in rules if parts)


def load_rules_from_ref(
    ref: str,
    flow_dir: str = "",
    flows_dir: str = "",
    repo_dir: str = "",
    wf_name: str = "",
    context: str = "schema",
) -> tuple[str, ...]:
    """Load bullet-list rules from `<file.md>#<section>`."""
    file_part, section = _split_rules_ref(ref, context)
    path = resolve_rules_file(
        file_part,
        flow_dir=flow_dir,
        flows_dir=flows_dir,
        repo_dir=repo_dir,
        wf_name=wf_name,
    )
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        raise _schema_error(f"bs schema: failed to read rules file {path}: {exc}") from exc
    body_lines = _extract_markdown_section_lines(text, section, ref, path, context)
    extracted = _parse_bullet_rules(body_lines)
    if not extracted:
        raise _schema_error(f"bs schema: {context} rules_ref '{ref}' resolved to 0 list items in {path}")
    return extracted


def resolve_all_rules(
    wf: WorkflowSpec,
    st: StateSpec,
    flows_dir: str = "",
    repo_dir: str = "",
) -> list[str]:
    """Resolve workflow- and state-level `rules_ref` entries and inline `rules` in emission order."""
    out: list[str] = []
    for ref in wf.rules_ref:
        out.extend(
            load_rules_from_ref(
                ref,
                flow_dir=wf.source_dir,
                flows_dir=flows_dir,
                repo_dir=repo_dir,
                wf_name=wf.name,
                context=wf.name,
            )
        )
    out.extend(wf.rules)
    for ref in st.rules_ref:
        out.extend(
            load_rules_from_ref(
                ref,
                flow_dir=wf.source_dir,
                flows_dir=flows_dir,
                repo_dir=repo_dir,
                wf_name=wf.name,
                context=f"{wf.name}.{st.name}",
            )
        )
    out.extend(st.rules)
    return out


def load_workflows(flows_dir: str | None = None, repo_dir: str = "") -> dict[str, WorkflowSpec]:
    """Load workflow schemas from `flows_dir/*/workflow.json` plus `.bootstrap/flows/*/workflow.json`."""
    fdir = flows_dir or load_paths().get("flows_dir", "")
    if not fdir or not os.path.isdir(fdir):
        raise _schema_error(f"bs schema: flows directory not found: {fdir}")
    workflows: dict[str, WorkflowSpec] = {}
    for path in sorted(glob.glob(os.path.join(fdir, "*", "workflow.json"))):
        wf = load_workflow_file(path)
        workflows[wf.name] = wf
    if repo_dir:
        repo_fdir = os.path.join(repo_dir, ".bootstrap", "flows")
        if os.path.isdir(repo_fdir):
            for path in sorted(glob.glob(os.path.join(repo_fdir, "*", "workflow.json"))):
                wf = load_workflow_file(path)
                workflows[wf.name] = wf
    if not workflows:
        raise _schema_error(f"bs schema: no workflow.json files found under {fdir}")
    return workflows


def load_workflow(
    name: str,
    schema_path: str = "",
    flows_dir: str | None = None,
    repo_dir: str = "",
) -> WorkflowSpec:
    """Load a workflow by explicit `--schema`, repo `.bootstrap/flows/<name>/workflow.json`, or built-in flows."""
    if schema_path:
        return load_workflow_file(schema_path)
    if not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise BsError(2, f"bs schema: invalid workflow name: {name}", _SCHEMA_NEXT_USAGE)
    if repo_dir:
        repo_override = os.path.join(repo_dir, ".bootstrap", "flows", name, "workflow.json")
        if os.path.isfile(repo_override):
            return load_workflow_file(repo_override)
    workflows = load_workflows(flows_dir=flows_dir)
    if name not in workflows:
        renamed = RENAMED_WORKFLOWS.get(name)
        if renamed:
            raise BsError(
                2,
                f"bs schema: unknown workflow: {name} (renamed to '{renamed}')",
                f"use --workflow {renamed} instead of {name}, then retry",
            )
        raise BsError(2, f"bs schema: unknown workflow: {name}", _SCHEMA_NEXT_USAGE)
    return workflows[name]


def validate_workflow(
    wf: WorkflowSpec,
    docs_map: dict[str, str],
    repo_dir: str = "",
    flows_dir: str = "",
) -> list[str]:
    """Validate one WorkflowSpec graph, actions, facts provider, rules_ref entries, predicates, and role docs."""
    errors: list[str] = []
    for fp in wf.facts:
        if fp not in VALID_FACT_PROVIDERS:
            errors.append(f"{wf.name}: unknown facts provider '{fp}' (expected one of {sorted(VALID_FACT_PROVIDERS)})")
    for ref in wf.rules_ref:
        try:
            load_rules_from_ref(
                ref,
                flow_dir=wf.source_dir,
                flows_dir=flows_dir,
                repo_dir=repo_dir,
                wf_name=wf.name,
                context=wf.name,
            )
        except BsError as exc:
            errors.append(exc.message)
    if wf.start_state not in wf.states:
        errors.append(f"{wf.name}: start_state '{wf.start_state}' does not exist")
        return errors

    visited: set[str] = set()
    queue = [wf.start_state]
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        st = wf.states[cur]
        for tr in st.transitions:
            if tr.target not in wf.states:
                errors.append(f"{wf.name}.{cur}: transition '{tr.trigger}' targets unknown state '{tr.target}'")
            elif tr.target not in visited:
                queue.append(tr.target)

    # `bs next` re-derives the active state from live facts on every call and follows only
    # transitions with a `when`; one without `when` documents the manual step the orchestrator
    # takes before re-running `bs next`. A non-terminal state that no `when` chain reaches is
    # never emitted, so its `next`, rules, and any ask_user safeguard silently never run.
    emitted: set[str] = set()
    queue = [wf.start_state]
    while queue:
        cur = queue.pop()
        if cur in emitted or cur not in wf.states:
            continue
        emitted.add(cur)
        queue.extend(tr.target for tr in wf.states[cur].transitions if tr.when is not None)

    def _check_reserved(keys: Any, where: str) -> None:
        for key in sorted(set(keys) & RESERVED_OUTPUT_KEYS):
            errors.append(f"{where}: output key '{key}' is reserved for `bs next` (rename it, e.g. '<PREFIX>_{key}')")

    _check_reserved([*wf.emit, *wf.emit_optional], wf.name)
    for st_name, st in wf.states.items():
        _check_reserved([*st.emit, *st.emit_optional], f"{wf.name}.{st_name}")
        for tr in st.transitions:
            _check_reserved([k for k in tr.set_values if k.isupper()], f"{wf.name}.{st_name}.{tr.trigger}")
        if st_name not in visited:
            errors.append(f"{wf.name}.{st_name}: unreachable state from '{wf.start_state}'")
        elif st_name not in emitted and not st.terminal:
            errors.append(
                f"{wf.name}.{st_name}: only reachable through transitions without `when`, so `bs next` never emits it "
                "(give an inbound transition a `when` over a live fact, or fold the state into the one before it)"
            )
        if st.action not in VALID_ACTIONS:
            errors.append(f"{wf.name}.{st_name}: invalid action '{st.action}'")
        if st.verify not in VALID_VERIFY_MODES:
            errors.append(f"{wf.name}.{st_name}: invalid verify mode '{st.verify}' (expected writer or readonly)")
        if st.terminal and st.transitions:
            errors.append(f"{wf.name}.{st_name}: terminal state has outgoing transitions")
        if not st.terminal and not st.transitions:
            errors.append(f"{wf.name}.{st_name}: non-terminal state has no outgoing transitions")
        if st.action == "evaluate" and not any(tr.when is not None for tr in st.transitions):
            errors.append(f"{wf.name}.{st_name}: evaluate state has no conditional transitions")
        for tr in st.transitions:
            if tr.when is not None:
                for fact_key, cond in tr.when.items():
                    if isinstance(cond, dict):
                        for op, arg in cond.items():
                            if op not in VALID_WHEN_OPS:
                                errors.append(f"{wf.name}.{st_name}.{tr.trigger}: unknown when operator '{op}' on '{fact_key}'")
                            if op == "in" and not isinstance(arg, list):
                                errors.append(f"{wf.name}.{st_name}.{tr.trigger}: operator 'in' on '{fact_key}' requires a list")
        for ref in st.rules_ref:
            try:
                load_rules_from_ref(
                    ref,
                    flow_dir=wf.source_dir,
                    flows_dir=flows_dir,
                    repo_dir=repo_dir,
                    wf_name=wf.name,
                    context=f"{wf.name}.{st_name}",
                )
            except BsError as exc:
                errors.append(exc.message)
        if st.role is not None:
            if not resolve_role_doc(st.role, docs_map, repo_dir=repo_dir):
                errors.append(
                    f"{wf.name}.{st_name}: role doc missing for '{st.role}' "
                    f"(expected workflows/roles/ or .bootstrap/roles/role-{st.role}.md)"
                )

    return errors


def _detect_repo_dir(schema_path: str = "") -> str:
    if schema_path:
        real = os.path.realpath(schema_path)
        parent = os.path.dirname(real)
        grandparent = os.path.dirname(parent)
        greatgrand = os.path.dirname(grandparent)
        if os.path.basename(parent) == "flows" and os.path.basename(grandparent) == ".bootstrap":
            return greatgrand
        if os.path.basename(grandparent) == "flows" and os.path.basename(greatgrand) == ".bootstrap":
            return os.path.dirname(greatgrand)
    try:
        res = run_git(["rev-parse", "--show-toplevel"])
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except BsError:
        pass
    return ""


def validate_schemas(paths: dict[str, Any] | None = None, schema_path: str = "", repo_dir: str = "") -> list[str]:
    """Validate all workflow JSON schemas (or one explicit schema file)."""
    loaded_paths = paths if paths is not None else load_paths()
    docs_map = loaded_paths.get("docs", {})
    flows_dir = _default_flows_dir(loaded_paths)
    effective_repo = repo_dir or _detect_repo_dir(schema_path)
    if schema_path:
        return validate_workflow(load_workflow_file(schema_path), docs_map, repo_dir=effective_repo, flows_dir=flows_dir)
    workflows = load_workflows(flows_dir=loaded_paths.get("flows_dir"), repo_dir=effective_repo)
    errors: list[str] = []
    for wf in workflows.values():
        errors.extend(validate_workflow(wf, docs_map, repo_dir=effective_repo, flows_dir=flows_dir))
    return errors


def render_mermaid(wf: WorkflowSpec) -> str:
    lines = ["flowchart TD"]
    for st in wf.states.values():
        label = st.name if not st.terminal else f"{st.name} (terminal)"
        lines.append(f'    {st.name}["{label}"]')
    for st in wf.states.values():
        for tr in st.transitions:
            edge = f"{tr.trigger} [{tr.guard}]" if tr.guard else tr.trigger
            edge = edge.replace('"', "'")
            lines.append(f'    {st.name} -->|"{edge}"| {tr.target}')
    return "\n".join(lines)


def render_text(wf: WorkflowSpec) -> str:
    lines = [f"workflow: {wf.name} (facts: {','.join(wf.facts)}, start: {wf.start_state})"]
    for ref in wf.rules_ref:
        lines.append(f"  rules_ref: {ref}")
    for rule in wf.rules:
        lines.append(f"  rule: {rule}")
    for st in wf.states.values():
        tag = " [terminal]" if st.terminal else f" [{st.action}]"
        role_note = f" role={st.role}" if st.role else ""
        verify_note = f" verify={st.verify}" if st.verify else ""
        lines.append(f"  - {st.name}{tag}{role_note}{verify_note}: {st.description}")
        for ref in st.rules_ref:
            lines.append(f"      rules_ref: {ref}")
        for rule in st.rules:
            lines.append(f"      rule: {rule}")
        for tr in st.transitions:
            g = f" ({tr.guard})" if tr.guard else ""
            lines.append(f"      --{tr.trigger}{g}--> {tr.target}")
    return "\n".join(lines)


_SCHEMA_USAGE = """\
Usage: bs schema [--workflow <name>] [--schema <path>] [--format text|json|mermaid] [--validate]
Inspect, export, or validate the declarative bootstrap workflow JSON schemas.
Exit: 0 ok, 2 usage, 4 schema validation failed.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_SCHEMA_NEXT_USAGE = (
    "fix the call (bs schema [--workflow <name>] [--schema <path>] [--format text|json|mermaid] [--validate]), then retry"
)


def cmd_schema(args: list[str], json_mode: bool = False) -> int:
    parser = BsParser(_SCHEMA_USAGE, _SCHEMA_NEXT_USAGE)
    parser.add_argument("--workflow", default="")
    parser.add_argument("--schema", default="")
    parser.add_argument("--format", default="json" if json_mode else "text")
    parser.add_argument("--validate", action="store_true")
    opts, _ = parser.parse(args)
    wf_filter, schema_path, fmt, validate = opts.workflow, opts.schema, opts.format, opts.validate

    if fmt not in ("text", "json", "mermaid"):
        raise BsError(2, f"bs schema: unknown format: {fmt}", _SCHEMA_NEXT_USAGE)

    repo_dir = _detect_repo_dir(schema_path)

    if validate:
        errors = validate_schemas(schema_path=schema_path, repo_dir=repo_dir)
        if errors:
            raise _schema_error("bs schema: validation failed:\n" + "\n".join(f"  - {e}" for e in errors))
        names = (
            [load_workflow_file(schema_path).name]
            if schema_path
            else sorted(load_workflows(repo_dir=repo_dir).keys())
        )
        if fmt == "json":
            print_json({"valid": True, "workflows": names})
        else:
            print(f"VALID workflows={','.join(names)}")
        return 0

    if schema_path:
        selected = [load_workflow_file(schema_path)]
    else:
        workflows = load_workflows(repo_dir=repo_dir)
        if wf_filter:
            if wf_filter not in workflows:
                renamed = RENAMED_WORKFLOWS.get(wf_filter)
                if renamed:
                    raise BsError(
                        2,
                        f"bs schema: unknown workflow: {wf_filter} (renamed to '{renamed}')",
                        f"use --workflow {renamed} instead of {wf_filter}, then retry",
                    )
                raise BsError(2, f"bs schema: unknown workflow: {wf_filter}", _SCHEMA_NEXT_USAGE)
            selected = [workflows[wf_filter]]
        else:
            selected = [workflows[k] for k in sorted(workflows.keys())]

    if fmt == "json":
        payload = {
            wf.name: {k: v for k, v in asdict(wf).items() if k != "source_dir"}
            for wf in selected
        }
        print_json(payload if (len(selected) > 1 and not wf_filter and not schema_path) else payload[selected[0].name])
    elif fmt == "mermaid":
        blocks = [f"%% workflow: {wf.name}\n{render_mermaid(wf)}" for wf in selected]
        print("\n\n".join(blocks))
    else:
        print("\n\n".join(render_text(wf) for wf in selected))
    return 0
