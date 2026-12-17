"""Review state kept in the PR body (`bs review state|get|record|set|ci`): Gate line, report, and the bs-review-state block."""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any

from bs_cli.pr import wait_pr_ci
from bs_cli.util import BsError, BsParser, run_gh

PLACEHOLDER = "*Automated AI review & fix cycle in progress...*"
FIX_SUBJECT_SUFFIX = ": address review feedback"
GATE_MARKER = "**Gate:**"
STATE_START = "<!-- bs-review-state:v1"
STATE_END = "-->"

STATE_BLOCK_RE = re.compile(
    re.escape(STATE_START) + r"\r?\n(.*?)\r?\n" + re.escape(STATE_END),
    re.DOTALL,
)
GATE_LINE_RE = re.compile(r"\*\*Gate(?::\*\*|\*\*:)\s*([A-Z_]+)")
GATE_MARKER_RE = re.compile(r"\*\*Gate(?::\*\*|\*\*:)")
GATE_CI_RE = re.compile(r"\bCI:\s*([a-z][a-z-]*)")
VALID_GATES = {"PASSED", "BLOCKED_BY_DEFECTS", "BLOCKED_BY_CI"}

_REVIEW_STATE_USAGE = """\
Usage: bs review state <branch>
       bs review get <branch>
       bs review record <branch> [--fix-used] [--fix-sha <sha>]... [--pass <label>]... [--defer <item>]... [--keep-gate <item>]...
       bs review set <branch> <GATE> <detail> [<report-file>]
       bs review ci <branch> <passes-run>
         (after `review set`; a BLOCKED_BY_DEFECTS gate is left as is and CI is not checked)
Exit: 0 ok, 2 usage, 3 gh failed, 4 malformed PR body (missing placeholder/Gate line or corrupted state block).
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_REVIEW_NEXT = {
    2: "fix the call as the error or usage above says, then retry",
    3: "gh failed (error above): retry once; if it fails again, stop and report the error",
    4: "stop and report: the PR body is missing its review marker or has a corrupted bs-review-state block",
}


def default_state() -> dict[str, Any]:
    return {
        "fix_used": False,
        "fix_shas": [],
        "passes": [],
        "deferred": [],
        "gate_changes_kept": [],
    }


def load_state(body: str) -> tuple[dict[str, Any], re.Match[str] | None]:
    matches = list(STATE_BLOCK_RE.finditer(body))
    if not matches:
        if STATE_START in body:
            raise BsError(4, "bs review: corrupted or unclosed state block in PR body", _REVIEW_NEXT[4])
        return default_state(), None
    m = matches[-1]
    raw = m.group(1).strip()
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("state must be a JSON object")
    except Exception as exc:
        raise BsError(4, f"bs review: corrupted state block in PR body: {exc}", _REVIEW_NEXT[4]) from exc

    st = default_state()
    fix_used = data.get("fix_used", False)
    if not isinstance(fix_used, bool):
        raise BsError(4, "bs review: corrupted 'fix_used' field in state block", _REVIEW_NEXT[4])
    st["fix_used"] = fix_used
    for key in ("fix_shas", "passes", "deferred", "gate_changes_kept"):
        val = data.get(key, [])
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise BsError(4, f"bs review: corrupted '{key}' field in state block", _REVIEW_NEXT[4])
        st[key] = list(val)
    return st, m


def _clean_line(text: str) -> str:
    return re.sub(r"[\r\n]+", " ", text).strip()


def _append_unique(lst: list[str], item: str) -> None:
    cleaned = _clean_line(item)
    if cleaned and cleaned not in lst:
        lst.append(cleaned)


def format_state(st: dict[str, Any]) -> str:
    lines = [
        f"FIX_USED={'true' if st['fix_used'] else 'false'}",
        f"FIX_SHAS={','.join(st['fix_shas']) if st['fix_shas'] else 'none'}",
        f"PASSES={', '.join(st['passes']) if st['passes'] else 'none'}",
    ]
    if st["deferred"]:
        for item in st["deferred"]:
            lines.append(f"DEFERRED {item}")
    else:
        lines.append("DEFERRED none")
    if st["gate_changes_kept"]:
        for item in st["gate_changes_kept"]:
            lines.append(f"KEPT_GATE {item}")
    else:
        lines.append("KEPT_GATE none")
    return "\n".join(lines)


def _fetch_body(branch: str, cwd: str | None = None) -> str:
    res = run_gh(["pr", "view", branch, "--json", "body"], cwd=cwd, missing_code=3, missing_next=_REVIEW_NEXT[3])
    if res.returncode != 0:
        raise BsError(3, res.stderr.strip(), _REVIEW_NEXT[3])
    try:
        data = json.loads(res.stdout)
    except Exception as exc:
        raise BsError(3, f"bs review: failed to parse gh output: {exc}", _REVIEW_NEXT[3]) from exc
    return data.get("body") or ""


def _edit_pr_body(branch: str, new_body: str, cwd: str | None = None) -> None:
    fd, tmp_path = tempfile.mkstemp(prefix="bs-review.body.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_body)
        res = run_gh(["pr", "edit", branch, "--body-file", tmp_path], cwd=cwd, missing_code=3, missing_next=_REVIEW_NEXT[3])
        if res.returncode != 0:
            raise BsError(3, res.stderr.strip(), _REVIEW_NEXT[3])
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def inspect_pr(branch: str, cwd: str | None = None) -> dict[str, Any]:
    """Read full PR review state + metadata from one `gh pr view` call."""
    res = run_gh(
        ["pr", "view", branch, "--json", "state,isDraft,baseRefName,body,commits"],
        cwd=cwd,
        missing_code=3,
        missing_next=_REVIEW_NEXT[3],
    )
    if res.returncode != 0:
        if "no pull requests found" in res.stderr:
            return {"exists": False, "state": "none", "base": "", "line": "none"}
        raise BsError(3, res.stderr.strip(), _REVIEW_NEXT[3])
    try:
        data = json.loads(res.stdout)
    except Exception as exc:
        raise BsError(3, f"bs review: failed to parse gh output: {exc}", _REVIEW_NEXT[3]) from exc

    gh_state = data.get("state", "")
    draft = bool(data.get("isDraft", False))
    base = data.get("baseRefName", "")
    body = data.get("body") or ""
    commits = data.get("commits") or []
    fixes = sum(
        1
        for c in commits
        if isinstance(c, dict) and str(c.get("messageHeadline", "")).endswith(FIX_SUBJECT_SUFFIX)
    )

    gate = ""
    gate_passes = 0
    gate_ci = ""
    for ln in body.splitlines():
        m = GATE_LINE_RE.search(ln)
        if m:
            gate = m.group(1)
            pm = re.search(r"\((\d+)\s+pass(?:es)?", ln)
            if pm:
                gate_passes = int(pm.group(1))
            cm = GATE_CI_RE.search(ln)
            if cm:
                gate_ci = cm.group(1)
            break

    triage_state, _ = load_state(body) if (PLACEHOLDER in body or STATE_START in body) else (default_state(), None)

    if gh_state == "MERGED":
        s = "merged"
    elif gh_state == "CLOSED":
        s = "closed"
    elif not draft:
        s = "ready"
    elif PLACEHOLDER in body:
        s = "fix-used" if (triage_state["fix_used"] or fixes > 0) else "in-review"
    else:
        s = f"gated:{gate}" if gate in VALID_GATES else "draft"

    return {
        "exists": True,
        "state": s,
        "base": base,
        "line": f"{s} {base}",
        "is_draft": draft,
        "has_placeholder": PLACEHOLDER in body,
        "has_gate_line": bool(GATE_MARKER_RE.search(body)),
        "gate": gate,
        "gate_passes": gate_passes,
        "ci": gate_ci,
        "triage": triage_state,
    }


def read_state(branch: str, cwd: str | None = None) -> str:
    return inspect_pr(branch, cwd=cwd)["line"]


def set_gate(branch: str, gate: str, detail: str, report: str = "", cwd: str | None = None) -> None:
    if gate not in VALID_GATES:
        raise BsError(2, _REVIEW_STATE_USAGE, _REVIEW_NEXT[2])
    if report and not os.path.isfile(report):
        raise BsError(2, f"bs review set: no such report file: {report}", _REVIEW_NEXT[2])

    body = _fetch_body(branch, cwd=cwd)
    line = f"{GATE_MARKER} {gate} ({detail})"
    lines = body.splitlines()

    if PLACEHOLDER in body:
        if not report:
            raise BsError(2, "bs review set: needs a <report-file> to replace the placeholder", _REVIEW_NEXT[2])
        with open(report, "r", encoding="utf-8") as f:
            report_lines = f.read().splitlines()
        out_lines: list[str] = []
        done = False
        seen_heading = False
        for ln in lines:
            if not done and PLACEHOLDER in ln:
                if not seen_heading or re.match(r"^##\s+Review Status", ln):
                    out_lines.append("## Review Status")
                    out_lines.append("")
                out_lines.append(line)
                out_lines.append("")
                out_lines.extend(report_lines)
                done = True
                continue
            if re.match(r"^#+\s", ln):
                seen_heading = bool(re.match(r"^##\s+Review Status\s*$", ln))
            out_lines.append(ln)
        new_body = "\n".join(out_lines) + "\n"
    elif GATE_MARKER_RE.search(body):
        if report:
            raise BsError(2, "bs review set: <report-file> only replaces the placeholder", _REVIEW_NEXT[2])
        out_lines = []
        done = False
        for ln in lines:
            if not done and GATE_MARKER_RE.search(ln):
                out_lines.append(line)
                done = True
                continue
            out_lines.append(ln)
        new_body = "\n".join(out_lines) + "\n"
    else:
        raise BsError(
            4,
            f"bs review set: PR body for {branch} has neither the review placeholder nor a Gate line",
            _REVIEW_NEXT[4],
        )

    _edit_pr_body(branch, new_body, cwd=cwd)


def record_state(branch: str, opts: list[str], cwd: str | None = None) -> dict[str, Any]:
    body = _fetch_body(branch, cwd=cwd)
    st, match = load_state(body)

    parser = BsParser("", _REVIEW_NEXT[2], prefix="bs review record")
    parser.add_argument("--fix-used", action="store_true")
    lists = {"--fix-sha": "fix_shas", "--pass": "passes", "--defer": "deferred", "--keep-gate": "gate_changes_kept"}
    for flag, key in lists.items():
        parser.add_argument(flag, dest=key, action="append", default=[])
    parsed, _ = parser.parse(opts)
    for flag, key in lists.items():
        values = getattr(parsed, key)
        if any(not v.strip() for v in values):
            raise BsError(2, f"bs review record: {flag} requires a non-empty value", _REVIEW_NEXT[2])
        for v in values:
            _append_unique(st[key], v)
    if parsed.fix_used or parsed.fix_shas:
        st["fix_used"] = True
    if not parsed.fix_used and not any(getattr(parsed, key) for key in lists.values()):
        raise BsError(2, "bs review record: requires at least one option", _REVIEW_NEXT[2])

    payload = json.dumps(st, separators=(",", ":"), ensure_ascii=False).replace("-->", "--\\u003e")
    block = f"{STATE_START}\n{payload}\n{STATE_END}"
    if match is not None:
        new_body = body[: match.start()] + block + body[match.end() :]
        if not new_body.endswith("\n"):
            new_body += "\n"
    else:
        trimmed = body.rstrip("\r\n")
        new_body = f"{trimmed}\n\n{block}\n" if trimmed else f"{block}\n"

    _edit_pr_body(branch, new_body, cwd=cwd)
    return st


def review_ci(top: str, branch: str, passes: str) -> tuple[str, str, str]:
    """Wait for CI, rewrite Gate line, mark PR ready on PASSED. Returns (status, ci, next_action).

    CI only decides between PASSED and BLOCKED_BY_CI once the review itself passed: a
    BLOCKED_BY_DEFECTS gate is left as is, and a body still holding the placeholder is refused.
    """
    info = inspect_pr(branch, cwd=top)
    if not info["exists"]:
        raise BsError(3, f"bs review ci: no PR for {branch}", _REVIEW_NEXT[3])
    base = info["base"]
    if info["has_placeholder"] or not info["gate"]:
        raise BsError(
            2,
            f"bs review ci: PR for {branch} has no review Gate line yet; run `bs review set` first",
            _REVIEW_NEXT[2],
        )
    if info["gate"] == "BLOCKED_BY_DEFECTS":
        return (
            "BLOCKED_BY_DEFECTS",
            "not-run",
            "leave the PR in Draft (the review is blocked, so CI was not checked), alert the user "
            "(BLOCKED_BY_DEFECTS), and return the PR URL with REVIEW_STATUS=BLOCKED_BY_DEFECTS",
        )

    try:
        result = wait_pr_ci(top, branch)
        ci_err = ""
    except BsError as exc:
        if exc.code == 2:
            raise BsError(2, exc.message, _REVIEW_NEXT[2]) from exc
        result = ""
        ci_err = exc.message

    if result == "pass":
        status, ci, detail = "PASSED", "pass", f"{passes}; CI: pass"
    elif result == "skipped":
        status, ci, detail = "PASSED", "skipped", f"{passes}; CI: skipped, no check ran"
    elif result == "none-configured":
        status, ci, detail = "PASSED", "none-configured", f"{passes}; CI: none configured"
    elif result.startswith("fail "):
        status, ci, detail = "BLOCKED_BY_CI", result, f"{passes}; failing: {result[len('fail ') :]}"
    elif result == "conflict":
        status, ci, detail = "BLOCKED_BY_CI", "conflict", f"{passes}; merge conflict with {base}"
    else:
        first_err = ci_err.splitlines()[0] if ci_err else ""
        status, ci, detail = "BLOCKED_BY_CI", "error", f"{passes}; CI wait failed: {first_err}"

    set_gate(branch, status, detail, cwd=top)
    if status == "PASSED":
        ready_res = run_gh(["pr", "ready", branch], cwd=top, missing_code=3, missing_next=_REVIEW_NEXT[3])
        if ready_res.returncode != 0:
            raise BsError(3, ready_res.stderr.strip(), _REVIEW_NEXT[3])

    if ci in ("pass", "none-configured"):
        nxt = "return the PR URL with REVIEW_STATUS=PASSED (the PR is marked ready)"
    elif ci == "skipped":
        nxt = (
            "tell the user CI did not test this PR (every check was skipped: a workflow `if:` "
            "excludes the branch; never say CI passed), then return the PR URL with REVIEW_STATUS=PASSED "
            "(the PR is marked ready)"
        )
    else:
        nxt = (
            f"leave the PR in Draft, alert the user ({detail}), "
            "and return the PR URL with REVIEW_STATUS=BLOCKED_BY_CI"
        )
    return status, ci, nxt

