"""PR CI wait (`bs pr ci`); `bs pr body` lives in pr_body.py."""

from __future__ import annotations

import json
import os
import time

from bs_cli.util import BsError, print_json, repo_root, run_gh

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
        from bs_cli.pr_body import cmd_pr_body  # lazy: pr_body -> review -> review_state -> pr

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
