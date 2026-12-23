"""Plan inspection, drift detection, and plan-branch setup (`bs plan ...`)."""

from __future__ import annotations

import glob
import os
import re
from typing import Any

from bs_cli import state_cache
from bs_cli.git_ops import commit_files
from bs_cli.util import BsError, has_ref, print_json, repo_root, run_git

_PLAN_STATE_USAGE = """\
Usage: bs plan state active | <plan-file>
       bs plan drift <plan-file> <base-branch>
       bs plan branch <plan-file>
  state active                    Active plans (Status Draft or In Progress) under plans/ and
                                  plans/v*/, one path per line, sorted; prints nothing when none
  state <plan-file>               One line: "closed", "open <task-id> <checked>/<total>", or
                                  "finishing <total>/<total>"
  drift <plan-file> <base-branch> Plans named in <plan-file>'s **Related:** line completed in
                                  origin/<base-branch>:plans/roadmap.md after <plan-file> changed
  branch <plan-file>              Set up feat/<plan-slug>, resolve base, and mark In Progress
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_PLAN_STATE_NEXT = (
    "fix the call as the error above says (run it inside the target repo on an existing plan file); "
    "if the plan itself lacks a **Status:** line or task boxes, stop and report"
)

_WORKTREE_NEXT = (
    "stop: tell the user to continue in that worktree or free the branch "
    "(switch that worktree, or git worktree remove <path>), then re-run; never force it"
)

_BRANCH_NEXT = {
    2: "stop and report the error above",
    3: "re-run once (it also pushes a header commit an earlier push left behind); if it fails again, stop and report",
    4: "stop and ask the user to commit or clean the paths above; never stash, discard, or commit them yourself",
    5: "stop and report the error above",
}


def _status_of(plan_path: str) -> str:
    with open(plan_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\*\*Status:\*\*\s*(.*)$", line)
            if m:
                return m.group(1).strip()
    return ""


def _base_of(plan_path: str) -> str:
    with open(plan_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\*\*Base branch:\*\*\s*(.*)$", line)
            if m:
                return m.group(1).replace("`", "").strip()
    return ""


def _slug_of(plan_rel: str) -> str:
    base = os.path.basename(plan_rel)
    if base.endswith(".md"):
        base = base[:-3]
    if base.endswith("-plan"):
        base = base[:-5]
    return base


def list_active_plans(top: str) -> list[str]:
    """Return sorted repo-root-relative paths of active (Draft / In Progress) plans."""
    skip = {"roadmap.md", "template.md", "follow-ups.md"}
    candidates = glob.glob(os.path.join(top, "plans", "*.md")) + glob.glob(
        os.path.join(top, "plans", "v*", "**", "*.md"), recursive=True
    )
    active: list[str] = []
    for abs_path in sorted(set(candidates)):
        if not os.path.isfile(abs_path):
            continue
        if os.path.basename(abs_path) in skip:
            continue
        if _status_of(abs_path) in ("Draft", "In Progress"):
            active.append(os.path.relpath(abs_path, top))
    return sorted(active)


def plan_for_branch(top: str, branch: str) -> str:
    """Repo-root-relative plan whose plan branch (`feat/<slug>`) is `branch`; "" unless exactly one matches."""
    if not branch.startswith("feat/"):
        return ""
    slug = branch[len("feat/") :]
    skip = {"roadmap.md", "template.md", "follow-ups.md"}
    candidates = (
        glob.glob(os.path.join(top, "plans", "*.md"))
        + glob.glob(os.path.join(top, "plans", "v*", "**", "*.md"), recursive=True)
        + glob.glob(os.path.join(top, "plans", "archive", "*.md"))
    )
    matches = sorted(
        {
            os.path.relpath(p, top)
            for p in candidates
            if os.path.isfile(p) and os.path.basename(p) not in skip and _slug_of(p) == slug
        }
    )
    return matches[0] if len(matches) == 1 else ""


_TASK_LINE_RE = re.compile(r"^\s*- \[([ xX])\] (Task\s+(.+))$")
_TASK_ID_RE = re.compile(r"^([A-Za-z0-9._-]+)(.*)$")


def parse_plan_tasks_text(text: str) -> list[dict[str, Any]]:
    """Return ordered task records under `## Implementation Tasks`, ignoring fenced blocks and `###` headings."""
    fence = False
    in_tasks = False
    tasks: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if re.match(r"^\s*(```|~~~)", line):
            fence = not fence
            continue
        if fence:
            continue
        if line.startswith("## "):
            in_tasks = bool(re.match(r"^## Implementation Tasks\s*$", line))
            continue
        if not in_tasks:
            continue
        tm = _TASK_LINE_RE.match(line)
        if tm:
            full_line = tm.group(2).strip()
            rest = tm.group(3).strip()
            im = _TASK_ID_RE.match(rest)
            if im:
                task_id = im.group(1)
                title = re.sub(r"^[\s:—–-]+", "", im.group(2)).strip()
            else:
                task_id = str(len(tasks) + 1)
                title = rest
            tasks.append(
                {
                    "checked": tm.group(1) != " ",
                    "id": task_id,
                    "title": title,
                    "line": full_line,
                }
            )
    return tasks


def parse_plan_tasks(abs_path: str) -> list[dict[str, Any]]:
    """Return ordered task records from a plan file path."""
    with open(abs_path, "r", encoding="utf-8") as f:
        return parse_plan_tasks_text(f.read())


def parse_plan_info(top: str, plan_arg: str) -> dict[str, Any]:
    """Parse plan state, counts, and next unchecked task."""
    rel = plan_arg[2:] if plan_arg.startswith("./") else plan_arg
    abs_path = os.path.join(top, rel)
    if not os.path.isfile(abs_path):
        raise BsError(2, f"bs plan state: no such plan file: {plan_arg}", _PLAN_STATE_NEXT)

    slug = _slug_of(rel)
    base_branch = _base_of(abs_path)
    if rel.startswith("plans/archive/"):
        return {
            "plan": rel,
            "slug": slug,
            "base_branch": base_branch,
            "state": "closed",
            "line": "closed",
            "task_id": "",
            "task_title": "",
            "task_line": "",
            "checked": 0,
            "total": 0,
        }

    status = _status_of(abs_path)
    if not status:
        raise BsError(2, f"bs plan state: no **Status:** line in {rel}", _PLAN_STATE_NEXT)
    if status.startswith("Completed"):
        return {
            "plan": rel,
            "slug": slug,
            "base_branch": base_branch,
            "state": "closed",
            "line": "closed",
            "task_id": "",
            "task_title": "",
            "task_line": "",
            "checked": 0,
            "total": 0,
        }

    tasks = parse_plan_tasks(abs_path)
    total = len(tasks)
    if total == 0:
        raise BsError(2, f"bs plan state: no task boxes under ## Implementation Tasks in {rel}", _PLAN_STATE_NEXT)

    checked = sum(1 for t in tasks if t["checked"])
    if checked == total:
        line_out = f"finishing {total}/{total}"
        return {
            "plan": rel,
            "slug": slug,
            "base_branch": base_branch,
            "state": "finishing",
            "line": line_out,
            "task_id": "",
            "task_title": "",
            "task_line": "",
            "checked": checked,
            "total": total,
        }

    first = next(t for t in tasks if not t["checked"])
    line_out = f"open {first['id']} {checked}/{total}"
    return {
        "plan": rel,
        "slug": slug,
        "base_branch": base_branch,
        "state": "open",
        "line": line_out,
        "task_id": first["id"],
        "task_title": first["title"],
        "task_line": first["line"],
        "checked": checked,
        "total": total,
    }


def _mentions_slug(haystack: str, slug: str) -> bool:
    def is_ident(ch: str) -> bool:
        return bool(ch) and bool(re.match(r"[A-Za-z0-9_-]", ch))

    rest = haystack
    while True:
        pos = rest.find(slug)
        if pos < 0:
            return False
        pre = "" if pos == 0 else rest[pos - 1]
        after = rest[pos + len(slug) :]
        if not is_ident(pre) and (not after or not is_ident(after[0]) or after.startswith("-plan.md")):
            return True
        rest = rest[pos + 1 :]


def compute_drift(top: str, plan_arg: str, base: str) -> list[str]:
    """Return sorted `<slug> <YYYY-MM-DD>` lines for related plans completed after plan_arg."""
    rel = plan_arg[2:] if plan_arg.startswith("./") else plan_arg
    abs_path = os.path.join(top, rel)
    if not os.path.isfile(abs_path):
        raise BsError(2, f"bs plan drift: no such plan file: {plan_arg}", _PLAN_STATE_NEXT)

    if has_ref(f"origin/{base}", top):
        base_ref = f"origin/{base}"
    elif has_ref(base, top):
        base_ref = base
    else:
        raise BsError(2, f"bs plan drift: unknown base ref: {base}", _PLAN_STATE_NEXT)

    related = ""
    with open(abs_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\*\*Related:\*\*\s*(.*)$", line)
            if m:
                related = m.group(1).strip()
                break
    if not related:
        return []

    plan_date = run_git(["log", "-1", "--format=%cs", base_ref, "--", rel], cwd=top).stdout.strip()
    if not plan_date:
        return []

    roadmap_res = run_git(["show", f"{base_ref}:plans/roadmap.md"], cwd=top)
    if roadmap_res.returncode != 0 or not roadmap_res.stdout:
        return []

    own_slug = _slug_of(rel)
    found: set[str] = set()
    link_re = re.compile(r"\(([^()\s]+\.md)\)")

    for row in roadmap_res.stdout.splitlines():
        if not row.startswith("|"):
            continue
        cm = re.search(r"Completed \((\d{4}-\d{2}-\d{2})\)", row)
        if not cm:
            continue
        completed_date = cm.group(1)
        if completed_date <= plan_date:
            continue
        cols = row.split("|")
        col1 = cols[1] if len(cols) >= 2 else ""
        slug = ""
        m1 = link_re.search(col1)
        if m1:
            slug = _slug_of(m1.group(1))
        else:
            matches = link_re.findall(row)
            if matches:
                slug = _slug_of(matches[-1])
        if not slug or slug == own_slug:
            continue
        if _mentions_slug(related, slug):
            found.add(f"{slug} {completed_date}")

    return sorted(found)


def setup_plan_branch(top: str, caller_cwd: str, plan_arg: str) -> dict[str, str]:
    """Set up feat/<plan-slug>, resolve base, update plan header, and push."""
    if not plan_arg:
        raise BsError(2, _PLAN_STATE_USAGE, "fix the call (bs plan branch <plan-file>), then retry")

    plan = plan_arg
    if os.path.isabs(plan):
        real_top = os.path.realpath(top)
        if plan.startswith(top.rstrip("/") + "/"):
            plan = plan[len(top.rstrip("/")) + 1 :]
        elif os.path.isfile(plan):
            real_plan = os.path.realpath(plan)
            if not real_plan.startswith(real_top.rstrip("/") + "/"):
                raise BsError(2, f"bs plan branch: plan file must be inside the repository: {plan_arg}", _BRANCH_NEXT[2])
            plan = real_plan[len(real_top.rstrip("/")) + 1 :]
        else:
            raise BsError(2, f"bs plan branch: no such plan file: {plan_arg}", _BRANCH_NEXT[2])
    else:
        # Resolve relative to caller_cwd if called from a subdir, falling back to repo-root-relative.
        cand = os.path.join(caller_cwd, plan)
        if os.path.isfile(cand) and not os.path.isfile(os.path.join(top, plan)):
            real_top = os.path.realpath(top)
            real_plan = os.path.realpath(cand)
            if real_plan.startswith(real_top.rstrip("/") + "/"):
                plan = real_plan[len(real_top.rstrip("/")) + 1 :]

    while plan.startswith("./"):
        plan = plan[2:]
    wrapped = f"/{plan}/"
    if wrapped.startswith("//") or "/../" in wrapped or "/./" in wrapped:
        raise BsError(2, f"bs plan branch: plan path must be repo-root-relative: {plan_arg}", _BRANCH_NEXT[2])

    abs_plan = os.path.join(top, plan)
    if not os.path.isfile(abs_plan):
        raise BsError(2, f"bs plan branch: no such plan file: {plan_arg}", _BRANCH_NEXT[2])
    if not _status_of(abs_plan):
        raise BsError(2, f"bs plan branch: no **Status:** line in {plan}", _BRANCH_NEXT[2])

    dirty = run_git(["status", "--porcelain"], cwd=top).stdout.rstrip("\n")
    if dirty:
        raise BsError(4, f"{dirty}\nbs plan branch: working tree is not clean; commit or clean these paths first", _BRANCH_NEXT[4])

    if run_git(["fetch", "-q", "--prune", "origin"], cwd=top).returncode != 0:
        raise BsError(3, "bs plan branch: git fetch origin failed", _BRANCH_NEXT[3])

    slug = _slug_of(plan)
    plan_branch = f"feat/{slug}"
    start = run_git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=top).stdout.strip()
    created = False

    def has_local(b: str) -> bool:
        return run_git(["show-ref", "--verify", "--quiet", f"refs/heads/{b}"], cwd=top).returncode == 0

    def has_remote(b: str) -> bool:
        return run_git(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}"], cwd=top).returncode == 0

    def checkout_or_die(args: list[str]) -> None:
        res = run_git(["checkout", "-q", *args], cwd=top)
        if res.returncode != 0:
            err = res.stderr.strip()
            if "already used by worktree" in err:
                raise BsError(2, f"{err}\nbs plan branch: {plan_branch} is checked out in another worktree", _WORKTREE_NEXT)
            raise BsError(3, f"{err}\nbs plan branch: git checkout {' '.join(args)} failed".strip(), _BRANCH_NEXT[3])

    def pull_or_die() -> None:
        res = run_git(["pull", "-q", "--ff-only"], cwd=top)
        if res.returncode != 0:
            err = res.stderr.strip()
            raise BsError(3, f"{err}\nbs plan branch: git pull on {plan_branch} failed".strip(), _BRANCH_NEXT[3])

    if has_local(plan_branch) or has_remote(plan_branch):
        checkout_or_die([plan_branch])
        if run_git(["rev-parse", "--verify", "--quiet", "@{upstream}"], cwd=top).returncode == 0:
            pull_or_die()
        elif has_remote(plan_branch):
            if run_git(["branch", "-q", "--set-upstream-to", f"origin/{plan_branch}", plan_branch], cwd=top).returncode != 0:
                raise BsError(3, f"bs plan branch: failed to track origin/{plan_branch}", _BRANCH_NEXT[3])
            pull_or_die()
        else:
            if run_git(["push", "-q", "-u", "origin", plan_branch], cwd=top).returncode != 0:
                raise BsError(3, f"bs plan branch: git push -u origin {plan_branch} failed", _BRANCH_NEXT[3])
        if not os.path.isfile(abs_plan):
            raise BsError(2, f"bs plan branch: {plan} does not exist on {plan_branch}", _BRANCH_NEXT[2])

    recorded = _base_of(abs_plan)
    base = ""
    if recorded and has_remote(recorded):
        base = recorded
    elif start in ("main", "master") or re.match(r"^v[0-9]", start) or start.startswith("release/"):
        base = start
    else:
        sym = run_git(["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"], cwd=top).stdout.strip()
        if sym.startswith("origin/"):
            base = sym[len("origin/") :]
        if not base:
            for cand in ("main", "master"):
                if has_remote(cand):
                    base = cand
                    break
        if not base:
            raise BsError(
                3,
                "bs plan branch: cannot resolve origin's default branch",
                "run git remote set-head origin -a, then re-run",
            )

    if not has_local(plan_branch) and not has_remote(plan_branch):
        if has_local(base) and has_remote(base):
            anc = run_git(["merge-base", "--is-ancestor", f"refs/heads/{base}", f"refs/remotes/origin/{base}"], cwd=top)
            from_ref = f"origin/{base}" if anc.returncode == 0 else base
        elif has_remote(base):
            from_ref = f"origin/{base}"
        else:
            from_ref = base

        if run_git(["rev-parse", "--verify", "--quiet", from_ref], cwd=top).returncode != 0:
            raise BsError(
                3,
                f"bs plan branch: base branch {base} not found locally or on origin",
                "stop and ask the user which base branch the plan should use",
            )
        if run_git(["cat-file", "-e", f"{from_ref}:{plan}"], cwd=top).returncode != 0:
            raise BsError(
                2,
                f"bs plan branch: {plan} is not committed on {base}",
                f"stop and ask the user to commit the plan on {base} first",
            )
        checkout_or_die(["--no-track", "-b", plan_branch, from_ref])
        if run_git(["push", "-q", "-u", "origin", plan_branch], cwd=top).returncode != 0:
            raise BsError(3, f"bs plan branch: git push -u origin {plan_branch} failed", _BRANCH_NEXT[3])
        created = True

    with open(abs_plan, "r", encoding="utf-8") as f:
        orig_text = f.read()

    keep = recorded == base
    out_lines: list[str] = []
    done = False
    for line in orig_text.splitlines(keepends=True):
        if not keep and line.startswith("**Base branch:**"):
            continue
        if not done and line.startswith("**Status:**"):
            nl = "\n" if line.endswith("\n") else ""
            body_line = line.rstrip("\r\n")
            if re.match(r"^\*\*Status:\*\*\s*Draft\s*$", body_line):
                body_line = "**Status:** In Progress  "
            out_lines.append(body_line + nl)
            if not keep:
                out_lines.append(f"**Base branch:** {base}  {nl or '\n'}")
            done = True
            continue
        out_lines.append(line)

    if not done:
        raise BsError(2, f"bs plan branch: no **Status:** line in {plan}", _BRANCH_NEXT[2])

    new_text = "".join(out_lines)
    committed = "none"
    if new_text != orig_text:
        with open(abs_plan, "w", encoding="utf-8") as f:
            f.write(new_text)
        run_git(["add", "--", plan], cwd=top)
        try:
            committed = commit_files(top, [f"docs({slug}): start plan"], [plan], only=False, exclude_hook="test")
        except BsError as exc:
            run_git(["checkout", "-q", "HEAD", "--", plan], cwd=top)
            err_msg = exc.message
            next_act = _BRANCH_NEXT[5]
            if "not found" in err_msg:
                next_act = "install the project's locked dependencies (AGENTS.md Commands, else e.g. npm ci), then re-run once"
            raise BsError(
                5,
                f"{err_msg}\nbs plan branch: commit of {plan} failed; its header edit was rolled back".strip(),
                next_act,
            ) from exc

    ahead = run_git(["rev-list", "@{upstream}..HEAD"], cwd=top).stdout.strip()
    if ahead:
        if run_git(["push", "-q", "origin", plan_branch], cwd=top).returncode != 0:
            raise BsError(3, f"bs plan branch: git push origin {plan_branch} failed", _BRANCH_NEXT[3])

    if created:
        head_full = run_git(["rev-parse", "HEAD"], cwd=top).stdout.strip()
        if head_full:
            state_cache.mark_reviewed(top, plan_branch, head_full)

    return {
        "PLAN_SLUG": slug,
        "PLAN_BRANCH": plan_branch,
        "BASE_BRANCH": base,
        "START_BRANCH": start,
        "CREATED": "true" if created else "false",
        "COMMITTED": committed,
    }


def cmd_plan(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _PLAN_STATE_USAGE, _PLAN_STATE_NEXT)
    sub = args[0]
    rest = args[1:]

    if sub == "state":
        if len(rest) != 1 or not rest[0]:
            raise BsError(2, _PLAN_STATE_USAGE, _PLAN_STATE_NEXT)
        top = repo_root(prefix="bs plan state", next_action=_PLAN_STATE_NEXT)
        if rest[0] == "active":
            plans = list_active_plans(top)
            if json_mode:
                print_json({"active": plans})
            elif plans:
                print("\n".join(plans))
            return 0
        info = parse_plan_info(top, rest[0])
        if json_mode:
            print_json(info)
        else:
            print(info["line"])
        return 0

    if sub == "drift":
        if len(rest) != 2 or not rest[0] or not rest[1]:
            raise BsError(2, _PLAN_STATE_USAGE, _PLAN_STATE_NEXT)
        top = repo_root(prefix="bs plan drift", next_action=_PLAN_STATE_NEXT)
        drifted = compute_drift(top, rest[0], rest[1])
        if json_mode:
            print_json({"drift": drifted})
        elif drifted:
            print("\n".join(drifted))
        return 0

    if sub == "branch":
        if len(rest) != 1 or not rest[0]:
            raise BsError(2, _PLAN_STATE_USAGE, "fix the call (bs plan branch <plan-file>), then retry")
        caller_cwd = os.getcwd()
        top = repo_root(prefix="bs plan branch", next_action=_BRANCH_NEXT[2])
        res = setup_plan_branch(top, caller_cwd, rest[0])
        if json_mode:
            print_json(res)
        else:
            print("\n".join(f"{k}={v}" for k, v in res.items()))
        return 0

    raise BsError(2, _PLAN_STATE_USAGE, _PLAN_STATE_NEXT)
