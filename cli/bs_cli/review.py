"""Review reply mechanical checker (`bs review check`) and `bs review` dispatcher."""

from __future__ import annotations

import os
import re
from typing import Any

from bs_cli.review_state import (
    _fetch_body,
    format_state,
    inspect_pr,
    load_state,
    read_state,
    record_state,
    review_ci,
    set_gate,
)
from bs_cli.util import BsError, BsParser, print_json, repo_root, strip_md_wrappers

_CHECK_USAGE = """\
Usage: bs review check --pass <N> [--accept <item>]... <reply-file>
       bs review followups <branch> <reply-file>...
       bs review state <branch>
       bs review get <branch>
       bs review record <branch> [--fix-used] [--fix-sha <sha>]... [--pass <label>]... [--accept <item>]...
       bs review set <branch> <GATE> <detail> [<report-file>]
       bs review ci <branch> <passes-run>
         (after `review set`; a BLOCKED_BY_DEFECTS gate is left as is and CI is not checked)
check: reads a reviewer reply and decides the triage. SUMMARY (pass 1): clean | needs-fix | needs-decision
  (a `(your call: ...)` item the user has not accepted); pass 2+: clean | blocked. --accept names an item the
  user accepted (matched by its text); it no longer counts as Blocking.
followups: appends every `### Follow-up` item to plans/follow-ups.md with the branch as provenance, skipping
  items already there, and prints FOLLOW_UPS_ADDED=<n>. Commit the file afterwards.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_CHECK_NEXT = {
    2: "fix the call (bs review check --pass <N> [--accept <item>]... <reply-file>), then retry",
    4: "read the child thread with t3_thread_read; if required sections are still missing, re-dispatch once, then report PENDING_REVIEW",
}
_REVIEW_NEXT_USAGE = "fix the call as the error or usage above says, then retry"

# Headings `bs review check` requires; `bs prompt reviewer|verifier` repeats them as the prompt's last line.
PASS1_SECTIONS = ("Blocking", "Follow-up", "Nit", "Probes")
PASSN_SECTIONS = ("Resolved", "Blocking", "Probes")

HR_RE = re.compile(r"^(?:[-*_]\s*){3,}$")
NONE_RE = re.compile(
    r"^(?:none(?:\s+found)?|n/?a|nothing(?:\s+(?:blocking|found|to\s+report))?"
    r"|no\s+(?:findings|items|issues|blocking|follow-?ups?|nits?)"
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


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def is_your_call(item: str) -> bool:
    return "(your call:" in item.lower()


def check_review_reply(pass_num: int, reply_file: str, accepted: list[str] | None = None) -> dict[str, Any]:
    """Parse a reviewer reply and decide its triage: what blocks, what the user must decide, what is a follow-up."""
    if pass_num <= 0 or not reply_file:
        raise BsError(2, _CHECK_USAGE, _CHECK_NEXT[2])
    if not os.path.isfile(reply_file):
        raise BsError(2, f"bs review check: reply file not found: {reply_file}", _CHECK_NEXT[2])
    with open(reply_file, "r", encoding="utf-8") as f:
        text = f.read()

    sections = parse_sections(text)
    missing = [h for h in (PASS1_SECTIONS if pass_num == 1 else PASSN_SECTIONS) if h.lower() not in sections]
    if missing:
        raise BsError(4, f"bs review check: missing required section(s): {', '.join(missing)}", _CHECK_NEXT[4])

    non_empty_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lgtm = bool(non_empty_lines and strip_md_wrappers(non_empty_lines[-1]) == "LGTM")

    wanted = [_norm(a) for a in accepted or [] if a.strip()]

    def is_accepted(item: str) -> bool:
        # One direction only: the accepted text must sit inside the item. A short item inside a longer
        # accepted text is a different finding and must still block.
        n = _norm(item)
        return any(a in n for a in wanted)

    blocking_all = parse_items(sections, "Blocking")
    accepted_items = [b for b in blocking_all if is_accepted(b)]
    blocking = [b for b in blocking_all if not is_accepted(b)]
    your_call = [b for b in blocking if is_your_call(b)]
    follow_ups = parse_items(sections, "Follow-up")
    nits = parse_items(sections, "Nit")

    if pass_num == 1:
        summary = "needs-decision" if your_call else "needs-fix" if blocking else "clean"
    else:
        summary = "blocked" if blocking else "clean"
    fields: dict[str, Any] = {
        "PASS": pass_num,
        "LGTM": lgtm,
        "BLOCKING": len(blocking),
        "YOUR_CALL": len(your_call),
        "ACCEPTED": len(accepted_items),
        "FOLLOW_UP": len(follow_ups),
        "NIT": len(nits),
        "SUMMARY": summary,
    }
    return {"fields": fields, "blocking": blocking, "your_call": your_call, "accepted": accepted_items, "follow_ups": follow_ups}


LEDGER_ENTRY_RE = re.compile(r"^\s*[-*]\s+(.*?)\s*$")
BRANCH_SUFFIX_RE = re.compile(r"\s*\([^()\s]+\)$")


def _ledger_entries(text: str) -> set[str]:
    """Normalized ledger entries, each with and without a trailing `(<branch>)`, for exact duplicate checks."""
    entries: set[str] = set()
    for line in text.splitlines():
        m = LEDGER_ENTRY_RE.match(line)
        if m:
            entries.add(_norm(m.group(1)))
            entries.add(_norm(BRANCH_SUFFIX_RE.sub("", m.group(1))))
    return entries


def record_followups(top: str, branch: str, reply_files: list[str]) -> list[str]:
    """Append each reply's `### Follow-up` items to plans/follow-ups.md; returns the items added."""
    items: list[str] = []
    for path in reply_files:
        if not os.path.isfile(path):
            raise BsError(2, f"bs review followups: reply file not found: {path}", _REVIEW_NEXT_USAGE)
        with open(path, "r", encoding="utf-8") as f:
            items += parse_items(parse_sections(f.read()), "Follow-up")
    ledger = os.path.join(top, "plans", "follow-ups.md")
    existing = ""
    if os.path.isfile(ledger):
        with open(ledger, "r", encoding="utf-8") as f:
            existing = f.read()
    seen = _ledger_entries(existing)
    added: list[str] = []
    for item in items:
        if _norm(item) in seen:
            continue
        seen.add(_norm(item))
        added.append(item)
    if added:
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        text = existing if existing else "# Follow-ups\n"
        if not text.endswith("\n"):
            text += "\n"
        text += "".join(f"- {item} ({branch})\n" for item in added)
        with open(ledger, "w", encoding="utf-8") as f:
            f.write(text)
    return added


def _cmd_check(args: list[str], json_mode: bool) -> int:
    parser = BsParser(_CHECK_USAGE, _CHECK_NEXT[2])
    parser.add_argument("--pass", dest="pass_str", default="")
    parser.add_argument("--accept", action="append", default=[])
    parser.add_argument("reply_file", nargs="?", default="")
    opts, _ = parser.parse(args)
    if not re.fullmatch(r"[0-9]+", opts.pass_str) or int(opts.pass_str) == 0 or not opts.reply_file:
        parser.error("")

    res = check_review_reply(int(opts.pass_str), opts.reply_file, accepted=opts.accept)
    if json_mode:
        print_json(res)
        return 0
    lines = [f"{k}={('true' if v else 'false') if isinstance(v, bool) else v}" for k, v in res["fields"].items()]
    lines += [f"YOUR_CALL: {it}" for it in res["your_call"]]
    lines += [f"BLOCKING: {it}" for it in res["blocking"] if it not in res["your_call"]]
    lines += [f"ACCEPTED: {it}" for it in res["accepted"]]
    lines += [f"FOLLOW_UP: {it}" for it in res["follow_ups"]]
    print("\n".join(lines))
    return 0


def _cmd_followups(args: list[str], json_mode: bool) -> int:
    if len(args) < 2 or not args[0] or args[0].startswith("-") or any(a.startswith("-") for a in args[1:]):
        raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
    top = repo_root(prefix="bs review followups", next_action=_REVIEW_NEXT_USAGE)
    added = record_followups(top, args[0], args[1:])
    if json_mode:
        print_json({"added": added})
    else:
        print("\n".join([f"FOLLOW_UPS_ADDED={len(added)}", *(f"ADDED: {it}" for it in added)]))
    return 0


def cmd_review(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _CHECK_USAGE, _REVIEW_NEXT_USAGE)
    sub = args[0]
    rest = args[1:]

    if sub == "check":
        return _cmd_check(rest, json_mode=json_mode)

    if sub == "followups":
        return _cmd_followups(rest, json_mode=json_mode)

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
