"""Review reply mechanical checker (`bs review check`) and `bs review` dispatcher."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli.pr import (
    _fetch_body,
    format_state,
    inspect_pr,
    load_state,
    read_state,
    record_state,
    review_ci,
    set_gate,
)
from bs_cli.util import BsError, has_ref, print_json, repo_root, run_git, strip_md_wrappers

_CHECK_USAGE = """\
Usage: bs review check --pass <N> --base <ref> [--fix-shas <csv|none>] <reply-file>
       bs review state <branch>
       bs review get <branch>
       bs review record <branch> [--fix-used] [--fix-sha <sha>]... [--pass <label>]... [--defer <item>]... [--keep-gate <item>]...
       bs review set <branch> <GATE> <detail> [<report-file>]
       bs review ci <branch> <passes-run>
         (after `review set`; a BLOCKED_BY_DEFECTS gate is left as is and CI is not checked)
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_CHECK_NEXT = {
    2: "fix the call (bs review check --pass <N> --base <ref> [--fix-shas <csv>] <reply-file>), then retry",
    4: "read the child thread with t3_thread_read; if required sections are still missing, re-dispatch once, then report PENDING_REVIEW",
}
_REVIEW_NEXT_USAGE = "fix the call as the error or usage above says, then retry"

# Headings `bs review check` requires; `bs prompt reviewer|verifier` repeats them as the prompt's last line.
PASS1_SECTIONS = ("High", "Medium", "Low", "Out of Scope", "Verification Probes Run")
PASSN_SECTIONS = ("Resolved", "Unresolved", "Verification Probes Run")

HR_RE = re.compile(r"^(?:[-*_]\s*){3,}$")
NONE_RE = re.compile(
    r"^(?:none(?:\s+found)?|n/?a|nothing(?:\s+(?:unresolved|missed|found|to\s+report))?"
    r"|no\s+(?:findings|items|issues|unresolved|missed|low|high|medium|out[- ]of[- ]scope)"
    r"(?:\s+(?:items|findings|issues))?|\(none\)|—|-)\.?$",
    re.IGNORECASE,
)


def _is_none(text: str) -> bool:
    cleaned = strip_md_wrappers(text)
    return not cleaned or bool(NONE_RE.match(cleaned))


def parse_sections(text: str) -> dict[str, list[str]]:
    """Parse `### <Heading>` sections outside fenced code blocks (case-insensitive, optional ':')."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    in_fence = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            if current is not None:
                sections[current].append(raw_line)
            continue
        if not in_fence:
            m = re.match(r"^###\s+(.+?)\s*$", raw_line)
            if m:
                current = m.group(1).strip().rstrip(":").lower()
                sections.setdefault(current, [])
                continue
        if current is not None:
            sections[current].append(raw_line)
    return sections


def parse_items(sections: dict[str, list[str]], name: str) -> list[str]:
    lines = sections.get(name.lower(), [])
    items: list[str] = []
    cur: str | None = None
    base_indent: int | None = None
    in_code = False
    for raw in lines:
        s = raw.strip()
        if s.startswith("```"):
            in_code = not in_code
            if cur is not None:
                cur += " " + s
            continue
        if in_code:
            if cur is not None:
                cur += " " + s
            continue
        if not s or HR_RE.match(s):
            if cur is not None:
                items.append(cur.strip())
                cur = None
            continue
        if strip_md_wrappers(s) == "LGTM":
            if cur is not None:
                items.append(cur.strip())
                cur = None
            continue
        indent = len(raw) - len(raw.lstrip())
        m = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", raw.lstrip())
        if m and (base_indent is None or indent <= base_indent + 1):
            if base_indent is None:
                base_indent = indent
            if cur is not None:
                items.append(cur.strip())
            cur = m.group(1).strip()
        elif cur is not None:
            cur += " " + s
        else:
            if not _is_none(s):
                items.append(s)
    if cur is not None:
        items.append(cur.strip())
    return [it for it in items if it and not _is_none(it)]


def matched_files(item: str, candidates: list[str]) -> list[str]:
    hits: list[str] = []
    for path in candidates:
        full_pat = r"(?<![A-Za-z0-9_./-])" + re.escape(path) + r"(?![A-Za-z0-9_./-])"
        base = os.path.basename(path)
        base_pat = r"(?<![A-Za-z0-9_./-])" + re.escape(base) + r"`?:"
        if re.search(full_pat, item) or (len(base) >= 3 and re.search(base_pat, item)):
            hits.append(path)
    return hits


def has_decision_tag(item: str) -> bool:
    low = item.lower()
    return "(plan design:" in low or "(gate change:" in low


def is_pre_existing(item: str) -> bool:
    return "(pre-existing)" in item.lower() and not has_decision_tag(item)


def check_review_reply(
    top: str,
    pass_num: int,
    base: str,
    reply_file: str,
    fix_shas: str = "",
) -> dict[str, Any]:
    """Mechanically check a reviewer reply file against git diff/fix files."""
    if pass_num <= 0 or not base or not reply_file:
        raise BsError(2, _CHECK_USAGE, _CHECK_NEXT[2])
    if not os.path.isfile(reply_file):
        raise BsError(2, f"bs review check: reply file not found: {reply_file}", _CHECK_NEXT[2])

    if not has_ref(base, top, kind="tree"):
        raise BsError(2, f"bs review check: unknown base ref: {base}", _CHECK_NEXT[2])

    diff_res = run_git(["diff", "--name-only", f"{base}...HEAD"], cwd=top)
    if diff_res.returncode != 0:
        diff_res = run_git(["diff", "--name-only", base, "HEAD"], cwd=top)
    if diff_res.returncode != 0:
        raise BsError(
            2,
            diff_res.stderr.strip() or f"bs review check: git diff failed for base: {base}",
            _CHECK_NEXT[2],
        )
    diff_files = sorted({ln.strip() for ln in diff_res.stdout.splitlines() if ln.strip()})

    fix_files_set: set[str] = set()
    if fix_shas and fix_shas != "none":
        for raw_sha in fix_shas.split(","):
            sha = "".join(raw_sha.split())
            if not sha:
                continue
            if not has_ref(sha, top, kind="commit"):
                raise BsError(2, f"bs review check: unknown fix commit: {sha}", _CHECK_NEXT[2])
            show_res = run_git(["show", "--name-only", "--format=", sha], cwd=top)
            if show_res.returncode != 0:
                raise BsError(
                    2,
                    show_res.stderr.strip() or f"bs review check: git show failed for commit: {sha}",
                    _CHECK_NEXT[2],
                )
            for ln in show_res.stdout.splitlines():
                if ln.strip():
                    fix_files_set.add(ln.strip())
    fix_files = sorted(fix_files_set)

    with open(reply_file, "r", encoding="utf-8") as f:
        text = f.read()

    required = list(PASS1_SECTIONS if pass_num == 1 else PASSN_SECTIONS)
    sections = parse_sections(text)
    missing = [h for h in required if h.lower() not in sections]
    if missing:
        raise BsError(
            4,
            f"bs review check: missing required section(s): {', '.join(missing)}",
            _CHECK_NEXT[4],
        )

    non_empty_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lgtm = bool(non_empty_lines and strip_md_wrappers(non_empty_lines[-1]) == "LGTM")

    decisions: list[tuple[str, str]] = []
    pre_existing: list[str] = []
    suspects: list[tuple[str, str, list[str]]] = []

    def extract_decisions(items: list[str]) -> None:
        for it in items:
            low = it.lower()
            if "(plan design:" in low:
                decisions.append(("plan-design", it))
            if "(gate change:" in low:
                decisions.append(("gate-change", it))

    if pass_num == 1:
        high = parse_items(sections, "High")
        medium = parse_items(sections, "Medium")
        low = parse_items(sections, "Low")
        oos = parse_items(sections, "Out of Scope")
        extract_decisions(high + medium)
        pre_existing.extend(it for it in (high + medium) if is_pre_existing(it))
        actionable = [it for it in (high + medium) if not is_pre_existing(it)]
        for sec_name, sec_items in (("Low", low), ("Out of Scope", oos)):
            for it in sec_items:
                hits = matched_files(it, diff_files)
                if hits:
                    suspects.append((sec_name, it, hits))
        if decisions or suspects:
            summary = "needs-triage"
        elif actionable:
            summary = "needs-fix"
        else:
            summary = "clean"
        kv: dict[str, Any] = {
            "PASS": pass_num,
            "LGTM": lgtm,
            "HIGH": len(high),
            "MEDIUM": len(medium),
            "LOW": len(low),
            "OUT_OF_SCOPE": len(oos),
            "DECISION_COUNT": len(decisions),
            "PRE_EXISTING_COUNT": len(pre_existing),
            "SUSPECT_OWNED_COUNT": len(suspects),
            "SUMMARY": summary,
        }
    else:
        unresolved = parse_items(sections, "Unresolved")
        missed = parse_items(sections, "Missed")
        oos = parse_items(sections, "Out of Scope")
        extract_decisions(unresolved + missed)
        pre_existing.extend(it for it in missed if is_pre_existing(it))
        actionable_missed = [it for it in missed if not is_pre_existing(it)]
        target_files = fix_files if (pass_num >= 3 and fix_files) else sorted(set(diff_files) | set(fix_files))
        for it in oos:
            hits = matched_files(it, target_files)
            if hits:
                suspects.append(("Out of Scope", it, hits))
        if unresolved:
            summary = "blocked"
        elif suspects:
            summary = "needs-triage"
        elif actionable_missed:
            summary = "missed"
        else:
            summary = "clean"
        kv = {
            "PASS": pass_num,
            "LGTM": lgtm,
            "UNRESOLVED": len(unresolved),
            "MISSED": len(missed),
            "OUT_OF_SCOPE": len(oos),
            "DECISION_COUNT": len(decisions),
            "PRE_EXISTING_COUNT": len(pre_existing),
            "SUSPECT_OWNED_COUNT": len(suspects),
            "SUMMARY": summary,
        }

    return {
        "fields": kv,
        "decisions": decisions,
        "pre_existing": pre_existing,
        "suspects": suspects,
    }


def _cmd_check(args: list[str], json_mode: bool) -> int:
    pass_str = ""
    base = ""
    fix_shas = ""
    reply_file = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--pass" and i + 1 < len(args):
            pass_str = args[i + 1]
            i += 2
        elif arg == "--base" and i + 1 < len(args):
            base = args[i + 1]
            i += 2
        elif arg == "--fix-shas" and i + 1 < len(args):
            fix_shas = args[i + 1]
            i += 2
        elif arg in ("-h", "--help") or arg.startswith("-"):
            raise BsError(2, _CHECK_USAGE, _CHECK_NEXT[2])
        else:
            if reply_file:
                raise BsError(2, _CHECK_USAGE, _CHECK_NEXT[2])
            reply_file = arg
            i += 1

    if not re.fullmatch(r"[0-9]+", pass_str) or int(pass_str) == 0 or not base or not reply_file:
        raise BsError(2, _CHECK_USAGE, _CHECK_NEXT[2])

    top = repo_root(prefix="bs review check", next_action=_CHECK_NEXT[2])
    res = check_review_reply(top, int(pass_str), base, reply_file, fix_shas=fix_shas)
    if json_mode:
        print_json(res)
    else:
        lines: list[str] = []
        for k, v in res["fields"].items():
            val = ("true" if v else "false") if isinstance(v, bool) else str(v)
            lines.append(f"{k}={val}")
        for kind, it in res["decisions"]:
            lines.append(f"DECISION {kind}: {it}")
        for it in res["pre_existing"]:
            lines.append(f"PRE_EXISTING: {it}")
        for sec_name, it, hits in res["suspects"]:
            lines.append(f"SUSPECT_OWNED {sec_name}: {it} (touches {','.join(hits)})")
        print("\n".join(lines))
    return 0


def cmd_review(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
    sub = args[0]
    rest = args[1:]

    if sub == "check":
        return _cmd_check(rest, json_mode=json_mode)

    if sub == "state":
        if len(rest) != 1 or not rest[0] or rest[0].startswith("-"):
            raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
        info = inspect_pr(rest[0])
        if json_mode:
            print_json(info)
        else:
            print(info["line"])
        return 0

    if sub == "get":
        if len(rest) != 1 or not rest[0] or rest[0].startswith("-"):
            raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
        body = _fetch_body(rest[0])
        st, _ = load_state(body)
        if json_mode:
            print_json(st)
        else:
            print(format_state(st))
        return 0

    if sub == "record":
        if len(rest) < 2 or not rest[0] or rest[0].startswith("-"):
            raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
        st = record_state(rest[0], rest[1:])
        if json_mode:
            print_json(st)
        else:
            print(format_state(st))
        return 0

    if sub == "set":
        if len(rest) not in (3, 4) or not rest[0] or not rest[2]:
            raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
        report = rest[3] if len(rest) == 4 else ""
        set_gate(rest[0], rest[1], rest[2], report)
        if json_mode:
            print_json(inspect_pr(rest[0]))
        else:
            print(read_state(rest[0]))
        return 0

    if sub == "ci":
        if len(rest) != 2 or not rest[0] or not rest[1]:
            raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
        top = repo_root(prefix="bs review ci", next_action=_REVIEW_NEXT_USAGE)
        status, ci, nxt = review_ci(top, rest[0], rest[1])
        if json_mode:
            print_json({"status": status, "ci": ci, "next": nxt})
        else:
            print(f"{status} {ci}")
            print(f"next: {nxt}")
        return 0

    raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
