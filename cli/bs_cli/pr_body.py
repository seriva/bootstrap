"""Draft PR body renderer (`bs pr body`): Summary, Completed Tasks, Quality Gates, implementer notes, review placeholder."""

from __future__ import annotations

import os

from bs_cli.plan import parse_plan_tasks
from bs_cli.review_state import PLACEHOLDER
from bs_cli.review import parse_items, parse_sections
from bs_cli.util import BsError, BsParser, print_json, repo_root

_PR_BODY_USAGE = """\
Usage: bs pr body --summary-file <file> (--plan <plan> | --task "<task>")
                  [--implementer-reply <file>] [--gate "<command: result>"]... [--final]
Prints the PR body: ## Summary (the file, verbatim), ## Completed Tasks (the plan's task lines,
or the standalone task), ## Quality Gates (the reply's gate line plus each --gate), ## Implementation
Notes (the reply's ### Deviations, ### Tests Changed, and ### Gate Changes, verbatim, when any), and
unless --final is set, the review placeholder that `bs review set` replaces.
Exit: 0 ok, 2 usage, missing file, or plan without task lines.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_PR_BODY_NEXT = 'fix the call (bs pr body --summary-file <file> (--plan <plan> | --task "<task>")), then retry'

# Implementer reply sections people reviewing the PR need; sightings stay review leads only.
NOTE_SECTIONS = ("Deviations", "Tests Changed", "Gate Changes")


def plan_task_lines(top: str, plan: str) -> list[str]:
    """First line of every `- [ ] Task` / `- [x] Task` item under `## Implementation Tasks`."""
    rel = plan[2:] if plan.startswith("./") else plan
    path = os.path.join(top, rel)
    if not os.path.isfile(path) and rel.startswith("plans/") and not rel.startswith("plans/archive/"):
        archived = os.path.join(top, "plans", "archive", os.path.basename(rel))
        if os.path.isfile(archived):
            path = archived
    if not os.path.isfile(path):
        raise BsError(2, f"bs pr body: no such plan file: {plan}", _PR_BODY_NEXT)
    return [f"- [{'x' if t['checked'] else ' '}] {t['line']}" for t in parse_plan_tasks(path)]


def _read(path: str, flag: str) -> str:
    if not os.path.isfile(path):
        raise BsError(2, f"bs pr body: no such {flag} file: {path}", _PR_BODY_NEXT)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _is_gate_line(line: str) -> bool:
    s = line.strip().lstrip("-* ")
    return s.startswith(("Full gate:", "Task gate:"))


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
    final: bool = False,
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

    if not final:
        out += [f"## Review Status: {PLACEHOLDER}", ""]
    return "\n".join(out)


def cmd_pr_body(args: list[str], json_mode: bool = False) -> int:
    parser = BsParser(_PR_BODY_USAGE, _PR_BODY_NEXT)
    for flag in ("--summary-file", "--plan", "--task", "--implementer-reply"):
        parser.add_argument(flag, default="")
    parser.add_argument("--gate", dest="gates", action="append", default=[])
    parser.add_argument("--final", action="store_true")
    opts, _ = parser.parse(args)

    plan, task = opts.plan, opts.task
    if not opts.summary_file or not (plan or task) or (task and plan):
        parser.error("")

    summary = _read(opts.summary_file, "--summary-file")
    if not summary.strip():
        raise BsError(2, "bs pr body: --summary-file is empty", _PR_BODY_NEXT)
    if plan:
        top = repo_root(prefix="bs pr body", next_action=_PR_BODY_NEXT)
        tasks = plan_task_lines(top, plan)
        if not tasks:
            raise BsError(2, f"bs pr body: no task lines under ## Implementation Tasks in {plan}", _PR_BODY_NEXT)
    else:
        tasks = [f"- [x] {task.strip()}"]
    reply = _read(opts.implementer_reply, "--implementer-reply") if opts.implementer_reply else ""

    body = render_body(summary, tasks, opts.gates, reply, final=opts.final)
    if json_mode:
        print_json({"body": body})
    else:
        print(body, end="")
    return 0
