"""Post-worker verification (`bs verify commits|mark-gated`): checks a writer's commits and gate line, and records gate checkpoints."""

from __future__ import annotations

import re

from bs_cli import state_cache
from bs_cli.git_ops import _ensure_clean_tree
from bs_cli.util import BsError, BsParser, has_ref, print_json, repo_root, run_git

_VERIFY_USAGE = """\
Usage: bs verify commits --branch <working-branch> --base <base-branch> --role <implementer|fixer> [options]
       bs verify mark-gated --branch <working-branch>     (records orchestrator gate pass for HEAD)
       bs verify mark-reviewed --branch <working-branch> [--head <rev>]  (records task review pass for HEAD or committed ancestor)
       bs verify mark-final-reviewed --branch <working-branch> [--head <rev>]  (records end-of-plan final review pass)
       bs verify mark-blocked --branch <working-branch> [--reason <text>]  (records blocked review at HEAD)
  --branch <name>       Expected current branch (HEAD)
  --base <branch>       Base branch or ref (checked as origin/<branch>, or literal ref/SHA if it already exists)
  --role <role>         implementer | fixer
  --plan <plan-file>    Plan file when verifying a plan task (allows Task gate)
  --since <sha>         Commit SHA before worker ran (required for Docs gate when branch has >1 commit)
  --gate-line <line>    Last line of the subagent's reply (Full gate: ..., Task gate: ..., or Docs gate: ...)
  --unconfirmed         Set when the reply says elsewhere a required gate command did not run
Prints KEY=value lines: HEAD, COMMIT_COUNT, GATE (lint-only|lint-and-tests|full-gate), REASON,
FILES (comma-separated files touched in the verified commits, or none), followed by one
"COMMIT <short-sha> <subject>" line per commit in <base>..HEAD.
Exit: 0 ok, 2 usage or unknown ref, 4 wrong branch, 5 dirty working tree or leftover .probes/,
      6 forbidden file edited by writer (plans/follow-ups.md).
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_VERIFY_NEXT_USAGE = "fix the call (bs verify commits --branch ... --base ... --role ...), then retry"
_FOLLOWUPS_COMMIT_RE = re.compile(r"^docs(\([^)]+\))?: record review follow-ups$")


def _strip_gate_line(raw: str) -> str:
    line = raw.strip()
    line = re.sub(r"^[-*]\s+", "", line)
    m = re.fullmatch(r"`(.+)`", line)
    if m:
        line = m.group(1)
    line = re.sub(r"^\*\*((?:Full|Task|Docs) gate)(?::\*\*|\*\*:)\s*", r"\1: ", line)
    m = re.fullmatch(r"\*\*(.+)\*\*", line)
    if m:
        line = m.group(1)
    m = re.fullmatch(r"`(.+)`", line)
    if m:
        line = m.group(1)
    line = re.sub(r"^((?:Full|Task|Docs) gate):\s+`(.+)`$", r"\1: \2", line)
    return line.strip()


def _check_clean_branch(top: str, branch: str) -> None:
    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
    if current != branch:
        raise BsError(
            4,
            f"bs verify: HEAD is '{current}', expected '{branch}'",
            "stop and report the branch mismatch",
        )
    _ensure_clean_tree(
        top,
        "bs verify",
        "stop and report the dirty paths above (if the worker stopped mid-run, see Interrupted worker in dispatch; never stash, discard, or commit them)",
    )


def cmd_verify(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)
    sub = args[0]
    rest = args[1:]

    parser = BsParser(_VERIFY_USAGE, _VERIFY_NEXT_USAGE)
    parser.add_argument("--branch", default="")
    if sub == "mark-gated":
        opts, _ = parser.parse(rest)
        branch = opts.branch
        if not branch:
            parser.error("")
        top = repo_root(prefix="bs verify", next_action="run inside TARGET_REPO")
        _check_clean_branch(top, branch)
        head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
        state_cache.write_checkpoint(
            top,
            branch,
            head_full,
            "orchestrator",
            "orchestrator-full-gate",
            "marked-gated",
            orchestrator_gated=True,
        )
        if json_mode:
            print_json({"branch": branch, "head": head_full, "gate": "orchestrator-full-gate"})
        else:
            print(f"BRANCH={branch}\nHEAD={head_full[:7]}\nGATE=orchestrator-full-gate")
        return 0

    if sub in ("mark-reviewed", "mark-final-reviewed"):
        parser.add_argument("--head", default="")
        opts, _ = parser.parse(rest)
        branch = opts.branch
        target_rev = opts.head.strip()
        if not branch:
            parser.error("")
        top = repo_root(prefix="bs verify", next_action="run inside TARGET_REPO")
        if target_rev:
            current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
            if current != branch:
                raise BsError(
                    4,
                    f"bs verify: HEAD is '{current}', expected '{branch}'",
                    "stop and report the branch mismatch",
                )
            res = run_git(["rev-parse", "-q", "--verify", f"{target_rev}^{{commit}}"], cwd=top)
            if res.returncode != 0 or not res.stdout.strip():
                raise BsError(2, f"bs verify: unknown --head commit: {target_rev}", "fix --head and retry")
            head_full = res.stdout.strip()
            anc = run_git(["merge-base", "--is-ancestor", head_full, "HEAD"], cwd=top)
            if anc.returncode != 0:
                raise BsError(2, f"bs verify: --head ({target_rev}) is not an ancestor of HEAD", "fix --head and retry")
        else:
            _check_clean_branch(top, branch)
            head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
        if sub == "mark-final-reviewed":
            state_cache.mark_final_reviewed(top, branch, head_full)
            if json_mode:
                print_json({"branch": branch, "head": head_full, "final_reviewed": True})
            else:
                print(f"BRANCH={branch}\nHEAD={head_full[:7]}\nFINAL_REVIEWED=true")
        else:
            state_cache.mark_reviewed(top, branch, head_full)
            if json_mode:
                print_json({"branch": branch, "head": head_full, "reviewed": True})
            else:
                print(f"BRANCH={branch}\nHEAD={head_full[:7]}\nREVIEWED=true")
        return 0

    if sub == "mark-blocked":
        parser.add_argument("--reason", default="BLOCKED_BY_DEFECTS")
        opts, _ = parser.parse(rest)
        branch = opts.branch
        if not branch:
            parser.error("")
        top = repo_root(prefix="bs verify", next_action="run inside TARGET_REPO")
        current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
        if current != branch:
            raise BsError(
                4,
                f"bs verify: HEAD is '{current}', expected '{branch}'",
                "stop and report the branch mismatch",
            )
        head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
        reason = opts.reason.strip() or "BLOCKED_BY_DEFECTS"
        state_cache.mark_blocked(top, branch, head_full, reason)
        if json_mode:
            print_json({"branch": branch, "head": head_full, "blocked": reason})
        else:
            print(f"BRANCH={branch}\nHEAD={head_full[:7]}\nBLOCKED={reason}")
        return 0

    if sub != "commits":
        raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)

    for opt in ("--base", "--role", "--plan", "--since", "--gate-line"):
        parser.add_argument(opt, default="")
    parser.add_argument("--unconfirmed", action="store_true")
    opts, _ = parser.parse(rest)
    branch, base, role, plan, since, gate_line = (
        opts.branch,
        opts.base,
        opts.role,
        opts.plan,
        opts.since,
        opts.gate_line,
    )
    unconfirmed = opts.unconfirmed
    if not branch or not base or role not in ("implementer", "fixer"):
        parser.error("")

    top = repo_root(prefix="bs verify", next_action="run inside TARGET_REPO")
    _check_clean_branch(top, branch)

    if has_ref(f"origin/{base}", top):
        base_ref = f"origin/{base}"
    elif has_ref(base, top):
        base_ref = base
    else:
        raise BsError(
            2,
            f"bs verify: unknown base ref: {base} (tried origin/{base} and {base})",
            "fetch origin or fix --base and retry",
        )

    if since:
        if not has_ref(since, top):
            raise BsError(2, f"bs verify: unknown --since commit: {since}", "fix --since and retry")
        anc = run_git(["merge-base", "--is-ancestor", since, "HEAD"], cwd=top)
        if anc.returncode != 0:
            raise BsError(2, f"bs verify: --since ({since}) is not an ancestor of HEAD", "fix --since and retry")

    head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
    head_short = run_git(["rev-parse", "--short", "HEAD"], cwd=top).stdout.strip()
    commit_count = int(run_git(["rev-list", "--count", f"{base_ref}..HEAD"], cwd=top).stdout.strip() or "0")

    check_range = f"{since}..HEAD" if since else f"{base_ref}..HEAD"
    touched_out = run_git(["diff", "--name-only", check_range], cwd=top).stdout
    touched_files = sorted({ln for ln in touched_out.splitlines() if ln})

    rev_list = [sha for sha in run_git(["rev-list", check_range], cwd=top).stdout.splitlines() if sha]
    for sha in rev_list:
        if not since:
            subj = run_git(["show", "-s", "--format=%s", sha], cwd=top).stdout.strip()
            if _FOLLOWUPS_COMMIT_RE.match(subj):
                continue
        changed = [p for p in run_git(["show", "--name-only", "--format=", sha], cwd=top).stdout.splitlines() if p]
        if "plans/follow-ups.md" in changed:
            raise BsError(
                6,
                f"bs verify: writer ({role}) edited plans/follow-ups.md",
                "writers must not edit plans/follow-ups.md (report sightings under ### Side Sightings instead); revert it or stop and report to the user",
            )

    files_csv = ",".join(touched_files) if touched_files else "none"
    line = _strip_gate_line(gate_line)

    gate = "full-gate"
    reason = ""
    full_m = re.match(r"^Full gate:\s+exit 0 @ ([0-9a-fA-F]{4,40})(?:\s|$)", line)
    task_m = re.match(r"^Task gate:\s+exit 0 @ ([0-9a-fA-F]{4,40})(?:\s|$)", line)
    docs_m = re.match(r"^Docs gate:\s+exit 0 @ ([0-9a-fA-F]{4,40})(?:\s|$)", line)

    if unconfirmed:
        reason = "unconfirmed"
    elif not line:
        reason = "missing-gate-line"
    elif full_m:
        claimed = full_m.group(1)
        res = run_git(["rev-parse", "-q", "--verify", f"{claimed}^{{commit}}"], cwd=top)
        if res.returncode == 0 and res.stdout.strip() == head_full:
            gate = "lint-and-tests"
            reason = "full-gate-verified"
        else:
            reason = "sha-mismatch"
    elif task_m:
        claimed = task_m.group(1)
        res = run_git(["rev-parse", "-q", "--verify", f"{claimed}^{{commit}}"], cwd=top)
        if not plan:
            reason = "task-gate-needs-plan"
        elif res.returncode == 0 and res.stdout.strip() == head_full:
            gate = "lint-and-tests"
            reason = "task-gate-verified"
        else:
            reason = "sha-mismatch"
    elif docs_m:
        claimed = docs_m.group(1)
        res = run_git(["rev-parse", "-q", "--verify", f"{claimed}^{{commit}}"], cwd=top)
        if role != "fixer":
            reason = "docs-gate-not-fixer"
        elif res.returncode != 0 or res.stdout.strip() != head_full:
            reason = "sha-mismatch"
        elif not since and commit_count != 1:
            reason = "docs-gate-needs-since"
        else:
            docs_only = bool(rev_list)
            for sha in rev_list:
                paths = [p for p in run_git(["show", "--name-only", "--format=", sha], cwd=top).stdout.splitlines() if p]
                if not paths:
                    docs_only = False
                    break
                for p in paths:
                    if not (p in ("CHANGELOG.md", "README.md") or p.startswith("docs/")):
                        docs_only = False
                        break
                if not docs_only:
                    break
            if docs_only:
                gate = "lint-only"
                reason = "docs-gate-verified"
            else:
                reason = "docs-gate-touched-non-docs"
    else:
        reason = "non-zero-or-incomplete"

    state_cache.write_checkpoint(top, branch, head_full, role, gate, reason, since, orchestrator_gated=False)

    commits_out = run_git(["log", "--format=COMMIT %h %s", f"{base_ref}..HEAD"], cwd=top).stdout.splitlines()
    if json_mode:
        print_json(
            {
                "HEAD": head_short,
                "COMMIT_COUNT": commit_count,
                "GATE": gate,
                "REASON": reason,
                "FILES": touched_files,
                "COMMITS": [c[len("COMMIT ") :] for c in commits_out if c.startswith("COMMIT ")],
            }
        )
    else:
        lines = [
            f"HEAD={head_short}",
            f"COMMIT_COUNT={commit_count}",
            f"GATE={gate}",
            f"REASON={reason}",
            f"FILES={files_csv}",
            *commits_out,
        ]
        print("\n".join(lines))
    return 0
