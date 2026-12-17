"""PR CI wait (`bs pr ci`) and PR review state management (`bs review state|get|record|set|ci`)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from typing import Any

from bs_cli.util import BsError, print_json, repo_root, run_gh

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

_PR_CI_USAGE = """\
Usage: bs pr ci <branch>
       bs pr body --summary-file <file> (--plan <plan> --phase <N> | --task "<task>") [--implementer-reply <file>] [--gate "<line>"]...
`pr ci` watches the checks of <branch>'s PR (gh pr checks --watch --fail-fast) and prints one line:
  pass | skipped | fail <check>,... | conflict | none-configured
Exit: 0 ok, 2 usage or not a repo, 3 gh failed after its retries (e.g. no PR for <branch>).
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_PR_CI_NEXT = {
    2: "fix the call (bs pr ci <branch>, inside the repo), then retry",
    3: "treat it as BLOCKED_BY_CI with the gh error above (e.g. no PR for the branch)",
}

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


# ---------------------------------------------------------------------------
# bs pr ci
# ---------------------------------------------------------------------------


def _json_field(text: str, key: str) -> str:
    """Return a top-level string field of a gh --json object, or "" when absent or malformed."""
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    return str(data.get(key, "")) if isinstance(data, dict) else ""


def wait_pr_ci(top: str, branch: str) -> str:
    """Wait for PR CI checks and return: pass | skipped | fail <csv> | conflict | none-configured."""
    interval = int(os.environ.get("BS_PR_CI_POLL_INTERVAL", "10"))
    limit = int(os.environ.get("BS_PR_CI_POLL_LIMIT", "3"))
    has_workflows = os.path.isdir(os.path.join(top, ".github", "workflows"))

    def checks_list() -> list[tuple[str, str]]:
        res = run_gh(
            ["pr", "checks", branch, "--json", "name,bucket"],
            cwd=top,
            missing_code=3,
            missing_next=_PR_CI_NEXT[3],
        )
        if res.returncode != 0:
            return []
        try:
            checks = json.loads(res.stdout)
        except ValueError:
            return []
        if not isinstance(checks, list):
            return []
        return [(str(c.get("bucket", "")), str(c.get("name", ""))) for c in checks if isinstance(c, dict)]

    retries = 0
    gh_retries = 0
    while True:
        res = run_gh(
            ["pr", "checks", branch, "--watch", "--fail-fast"],
            cwd=top,
            missing_code=3,
            missing_next=_PR_CI_NEXT[3],
        )
        out = "\n".join(part for part in (res.stdout.rstrip("\n"), res.stderr.rstrip("\n")) if part).strip()
        if res.returncode == 0:
            rows = checks_list()
            if rows and all(bucket == "skipping" for bucket, _ in rows):
                return "skipped"
            return "pass"

        if "no checks reported" in out:
            m_res = run_gh(
                ["pr", "view", branch, "--json", "mergeable"],
                cwd=top,
                missing_code=3,
                missing_next=_PR_CI_NEXT[3],
            )
            if m_res.returncode == 0 and _json_field(m_res.stdout, "mergeable") == "CONFLICTING":
                return "conflict"
            if has_workflows and retries < limit:
                retries += 1
                if interval > 0:
                    time.sleep(interval)
                continue
            return "none-configured"

        rows = checks_list()
        failed = [name for bucket, name in rows if bucket in ("fail", "cancel")]
        if failed:
            return f"fail {','.join(failed)}"

        if "no pull requests found" not in out and gh_retries < limit:
            gh_retries += 1
            if interval > 0:
                time.sleep(interval)
            continue

        raise BsError(3, out or "bs pr ci: gh pr checks failed", _PR_CI_NEXT[3])


def cmd_pr(args: list[str], json_mode: bool = False) -> int:
    if args and args[0] == "body":
        from bs_cli.pr_body import cmd_pr_body  # lazy: pr_body imports review, which imports pr

        return cmd_pr_body(args[1:], json_mode=json_mode)
    if len(args) != 2 or args[0] != "ci" or not args[1] or args[1].startswith("-"):
        raise BsError(2, _PR_CI_USAGE, _PR_CI_NEXT[2])
    top = repo_root(prefix="bs pr ci", next_action=_PR_CI_NEXT[2])
    result = wait_pr_ci(top, args[1])
    if json_mode:
        print_json({"branch": args[1], "result": result})
    else:
        print(result)
    return 0


# ---------------------------------------------------------------------------
# review state / get / record / set / ci
# ---------------------------------------------------------------------------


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

    i = 0
    changed = False
    while i < len(opts):
        flag = opts[i]
        if flag == "--fix-used":
            st["fix_used"] = True
            changed = True
            i += 1
        elif flag in ("--fix-sha", "--pass", "--defer", "--keep-gate"):
            if i + 1 >= len(opts) or not opts[i + 1].strip():
                raise BsError(2, f"bs review record: {flag} requires a non-empty value", _REVIEW_NEXT[2])
            val = opts[i + 1]
            if flag == "--fix-sha":
                st["fix_used"] = True
                _append_unique(st["fix_shas"], val)
            elif flag == "--pass":
                _append_unique(st["passes"], val)
            elif flag == "--defer":
                _append_unique(st["deferred"], val)
            elif flag == "--keep-gate":
                _append_unique(st["gate_changes_kept"], val)
            changed = True
            i += 2
        else:
            raise BsError(2, f"bs review record: unknown option: {flag}", _REVIEW_NEXT[2])

    if not changed:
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
