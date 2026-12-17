"""Draft PR body renderer (`bs pr body`): Summary, Completed Tasks, Quality Gates, implementer notes, review placeholder."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli.pr import PLACEHOLDER
from bs_cli.review import parse_items, parse_sections
from bs_cli.util import BsError, print_json, repo_root

_PR_BODY_USAGE = """\
Usage: bs pr body --summary-file <file> (--plan <plan> --phase <N> | --task "<task>")
                  [--implementer-reply <file>] [--gate "<command: result>"]...
Prints the Draft PR body: ## Summary (the file, verbatim), ## Completed Tasks (the phase's task lines from
the plan, or the task), ## Quality Gates (the reply's `Full gate:` line plus each --gate), ## Implementation
Notes (the reply's ### Deviations, ### Tests Changed, and ### Gate Changes, verbatim, when any), and the
review placeholder that `bs review set` replaces.
Exit: 0 ok, 2 usage, missing file, or phase without task lines.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_PR_BODY_NEXT = 'fix the call (bs pr body --summary-file <file> (--plan <plan> --phase <N> | --task "<task>")), then retry'

# Implementer reply sections people reviewing the PR need; sightings stay review leads only.
NOTE_SECTIONS = ("Deviations", "Tests Changed", "Gate Changes")


def phase_task_lines(top: str, plan: str, phase: int) -> list[str]:
    """First line of every `- [ ] Task` / `- [x] Task` item under `### Phase <phase>` in ## Implementation Tasks."""
    rel = plan[2:] if plan.startswith("./") else plan
    path = os.path.join(top, rel)
    if not os.path.isfile(path):
        raise BsError(2, f"bs pr body: no such plan file: {plan}", _PR_BODY_NEXT)
    fence = in_tasks = in_phase = False
    tasks: list[str] = []
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if re.match(r"^\s*(```|~~~)", line):
                fence = not fence
                continue
            if fence:
                continue
            if line.startswith("## "):
                in_tasks = bool(re.match(r"^## Implementation Tasks\s*$", line))
                in_phase = False
                continue
            if not in_tasks:
                continue
            pm = re.match(r"^### Phase ([0-9]+)\b", line)
            if pm:
                in_phase = int(pm.group(1)) == phase
                continue
            if line.startswith("### "):
                in_phase = False
                continue
            tm = re.match(r"^\s*- \[([ xX])\] (Task .*)$", line)
            if in_phase and tm:
                box = " " if tm.group(1) == " " else "x"
                tasks.append(f"- [{box}] {tm.group(2).strip()}")
    return tasks


def _read(path: str, flag: str) -> str:
    if not os.path.isfile(path):
        raise BsError(2, f"bs pr body: no such {flag} file: {path}", _PR_BODY_NEXT)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _is_gate_line(line: str) -> bool:
    return line.strip().lstrip("-* ").startswith("Full gate:")


def _section_text(sections: dict[str, list[str]], name: str) -> str:
    # The reply's closing `Full gate:` line goes under Quality Gates, not into the last section.
    lines = [ln for ln in sections.get(name.lower(), []) if not _is_gate_line(ln)]
    if not parse_items({name.lower(): lines}, name):
        return ""
    return "\n".join(lines).strip()


def render_body(
    summary: str,
    tasks: list[str],
    gates: list[str],
    reply: str = "",
) -> str:
    out = ["## Summary", "", summary.strip(), "", "## Completed Tasks", "", *tasks, ""]

    gate_items: list[str] = []
    if reply:
        for ln in reply.splitlines():
            if _is_gate_line(ln):
                gate_items = [ln.strip().lstrip("-* ").strip()]
    gate_items.extend(g.strip() for g in gates if g.strip())
    out += ["## Quality Gates", ""]
    out += [f"- [x] {g}" for g in gate_items] if gate_items else ["- None reported"]
    out.append("")

    if reply:
        sections = parse_sections(reply)
        notes = [(name, _section_text(sections, name)) for name in NOTE_SECTIONS]
        notes = [(name, text) for name, text in notes if text]
        if notes:
            out += ["## Implementation Notes", ""]
            for name, text in notes:
                out += [f"### {name}", "", text, ""]

    out += [f"## Review Status: {PLACEHOLDER}", ""]
    return "\n".join(out)


def cmd_pr_body(args: list[str], json_mode: bool = False) -> int:
    opts: dict[str, Any] = {"gates": []}
    val_flags = {
        "--summary-file": "summary_file",
        "--plan": "plan",
        "--phase": "phase",
        "--task": "task",
        "--implementer-reply": "reply_file",
    }
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in val_flags or arg == "--gate":
            if i + 1 >= len(args):
                raise BsError(2, _PR_BODY_USAGE, _PR_BODY_NEXT)
            if arg == "--gate":
                opts["gates"].append(args[i + 1])
            else:
                opts[val_flags[arg]] = args[i + 1]
            i += 2
        else:
            raise BsError(2, _PR_BODY_USAGE, _PR_BODY_NEXT)

    plan, phase, task = opts.get("plan", ""), str(opts.get("phase", "")), opts.get("task", "")
    if not opts.get("summary_file") or not ((plan and phase.isdigit()) or task) or (task and plan):
        raise BsError(2, _PR_BODY_USAGE, _PR_BODY_NEXT)

    summary = _read(opts["summary_file"], "--summary-file")
    if not summary.strip():
        raise BsError(2, "bs pr body: --summary-file is empty", _PR_BODY_NEXT)
    if plan:
        top = repo_root(prefix="bs pr body", next_action=_PR_BODY_NEXT)
        tasks = phase_task_lines(top, plan, int(phase))
        if not tasks:
            raise BsError(2, f"bs pr body: no task lines under ### Phase {phase} in {plan}", _PR_BODY_NEXT)
    else:
        tasks = [f"- [x] {task.strip()}"]
    reply = _read(opts["reply_file"], "--implementer-reply") if opts.get("reply_file") else ""

    body = render_body(summary, tasks, opts["gates"], reply)
    if json_mode:
        print_json({"body": body})
    else:
        print(body, end="")
    return 0
