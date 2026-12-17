"""Git-focused CLI subcommands: tree, branch, commit, worktree, diff, verify."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any

from bs_cli import state_cache
from bs_cli.util import BsError, has_ref, print_json, repo_root, run_gh, run_git

# ---------------------------------------------------------------------------
# tree: hash | dirty | baseline | probes
# ---------------------------------------------------------------------------

_TREE_USAGE = """\
Usage: bs tree <command>
  hash                    One hash of the working-tree state: HEAD, status, diffs, and
                          untracked file contents, exec bits, and symlink targets
  dirty                   Paths already dirty (modified, staged, or untracked), sorted
  baseline -- <path>...   "<blob-sha|missing|non-file> <path>" per path, in order,
                          then "staged <sha>" for the staged diff of those paths
  probes                  Create .probes/ in the repo root, hide it via git info/exclude,
                          and print its path (delete it before gating, committing, returning)
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_TREE_NEXT = "fix the call as the usage or error above says (run it inside the target repo), then retry"


def _walk_untracked_entry(top: str, rel_entry: str, buf: list[bytes]) -> None:
    """Append deterministic content/exec/symlink records for an untracked path or directory."""
    start = os.path.join(top, rel_entry)
    if not os.path.lexists(start):
        return

    files: list[str] = []
    exec_files: list[str] = []
    symlinks: list[tuple[str, str]] = []

    def visit(abs_path: str, disp_rel: str) -> None:
        st = os.lstat(abs_path)
        mode = st.st_mode
        if stat.S_ISLNK(mode):
            symlinks.append((disp_rel, os.readlink(abs_path)))
        elif stat.S_ISDIR(mode):
            if os.path.basename(abs_path) == ".git":
                return
            for child in sorted(os.listdir(abs_path)):
                if child == ".git":
                    continue
                visit(os.path.join(abs_path, child), f"{disp_rel}/{child}")
        elif stat.S_ISREG(mode):
            files.append(disp_rel)
            if mode & stat.S_IXUSR:
                exec_files.append(disp_rel)

    visit(start, f"./{rel_entry.lstrip('./')}")

    for frel in files:
        buf.append(f"{frel}\n".encode("utf-8", errors="surrogateescape"))
        res = run_git(["hash-object", "--no-filters", "--", frel], cwd=top, text=False)
        if res.returncode == 0:
            buf.append(res.stdout)
    for frel in exec_files:
        buf.append(f"{frel}\n".encode("utf-8", errors="surrogateescape"))
    for lrel, target in symlinks:
        buf.append(f"{lrel}\n{target}\n".encode("utf-8", errors="surrogateescape"))


def cmd_tree(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _TREE_USAGE, _TREE_NEXT)
    top = repo_root(prefix="bs tree", next_action=_TREE_NEXT)
    env = {"GIT_OPTIONAL_LOCKS": "0"}
    had_head = has_ref("HEAD", top)
    sub = args[0]
    rest = args[1:]

    if sub == "hash":
        if rest:
            raise BsError(2, _TREE_USAGE, _TREE_NEXT)
        chunks: list[bytes] = []
        if had_head:
            head_res = run_git(["rev-parse", "-q", "--verify", "HEAD"], cwd=top, env=env, text=False)
            chunks.append(head_res.stdout)
        else:
            chunks.append(b"unborn\n")

        chunks.append(run_git(["status", "--porcelain", "--untracked-files=all"], cwd=top, env=env, text=False).stdout)
        diff_args = ["diff", "HEAD"] if had_head else ["diff"]
        chunks.append(run_git(diff_args, cwd=top, env=env, text=False).stdout)
        chunks.append(run_git(["diff", "--cached"], cwd=top, env=env, text=False).stdout)

        untracked_raw = run_git(
            ["ls-files", "--others", "--exclude-standard", "-z"], cwd=top, env=env, text=False
        ).stdout
        for raw_path in untracked_raw.split(b"\x00"):
            if raw_path:
                _walk_untracked_entry(top, raw_path.decode("utf-8", errors="surrogateescape"), chunks)

        if os.path.lexists(os.path.join(top, ".probes")):
            chunks.append(b".probes\n")
            _walk_untracked_entry(top, ".probes", chunks)

        hashed = run_git(["hash-object", "--stdin"], cwd=top, env=env, input_bytes=b"".join(chunks), text=True)
        if hashed.returncode != 0:
            raise BsError(2, hashed.stderr.strip() or "bs tree: hash-object failed", _TREE_NEXT)
        digest = hashed.stdout.strip()
        if json_mode:
            print_json({"hash": digest})
        else:
            print(digest)
        return 0

    if sub == "dirty":
        if rest:
            raise BsError(2, _TREE_USAGE, _TREE_NEXT)
        diff_args = ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames"]
        if had_head:
            diff_args.append("HEAD")
        paths: set[str] = set()
        for git_args in (
            diff_args,
            ["-c", "core.quotePath=false", "diff", "--cached", "--name-only", "--no-renames"],
            ["-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard"],
        ):
            out = run_git(git_args, cwd=top, env=env).stdout
            for ln in out.splitlines():
                if ln:
                    paths.add(ln)
        sorted_paths = sorted(paths)
        if json_mode:
            print_json({"dirty": sorted_paths})
        elif sorted_paths:
            print("\n".join(sorted_paths))
        return 0

    if sub == "baseline":
        if rest and rest[0] == "--":
            rest = rest[1:]
        if not rest:
            raise BsError(2, _TREE_USAGE, _TREE_NEXT)
        entries: list[str] = []
        for p in rest:
            full = os.path.join(top, p)
            if os.path.isfile(full):
                res = run_git(["hash-object", "--no-filters", "--", p], cwd=top, env=env)
                entries.append(f"{res.stdout.strip()} {p}")
            elif os.path.lexists(full):
                entries.append(f"non-file {p}")
            else:
                entries.append(f"missing {p}")
        staged_diff = run_git(
            ["--literal-pathspecs", "diff", "--cached", "--no-renames", "--", *rest],
            cwd=top,
            env=env,
            text=False,
        ).stdout
        staged_sha = run_git(["hash-object", "--stdin"], cwd=top, env=env, input_bytes=staged_diff).stdout.strip()
        entries.append(f"staged {staged_sha}")
        if json_mode:
            print_json({"baseline": entries[:-1], "staged": staged_sha})
        else:
            print("\n".join(entries))
        return 0

    if sub == "probes":
        if rest:
            raise BsError(2, _TREE_USAGE, _TREE_NEXT)
        exclude = run_git(["rev-parse", "--git-path", "info/exclude"], cwd=top).stdout.strip()
        exclude = exclude if os.path.isabs(exclude) else os.path.join(top, exclude)
        text = ""
        if os.path.isfile(exclude):
            with open(exclude, encoding="utf-8", errors="surrogateescape") as f:
                text = f.read()
        if ".probes/" not in text.splitlines():
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            with open(exclude, "a", encoding="utf-8", errors="surrogateescape") as f:
                f.write(("\n" if text and not text.endswith("\n") else "") + ".probes/\n")
        probes = os.path.join(top, ".probes")
        os.makedirs(probes, exist_ok=True)
        if json_mode:
            print_json({"probes": probes})
        else:
            print(probes)
        return 0

    raise BsError(2, _TREE_USAGE, _TREE_NEXT)


# ---------------------------------------------------------------------------
# commit
# ---------------------------------------------------------------------------

_COMMIT_USAGE = """\
Usage: bs commit [--only] [--exclude-hook <name>] -m <msg> [-m <msg>]... -- <allowed-path>...
  --only                  Commit exactly the given paths (git commit --only); other staged
                          changes stay staged. Directory prefixes (ending in /) are rejected.
  --exclude-hook <name>   lefthook command to skip on commit via LEFTHOOK_EXCLUDE (default: test;
                          '' runs every hook command)
  -m <msg>                Commit message paragraph; repeat for subject and body. The subject
                          (first line of the first -m) must be ≤72 chars
  <allowed-path>          Repo-root-relative paths the commit may contain ("./" prefix allowed);
                          "dir/" matches everything under dir/. An allow-list only: bs commit
                          never stages; without --only, `git add` the changes first
Exit: 0 committed (prints short SHA), 2 usage, 3 stray staged paths (nothing committed),
      4 commit undone because other paths got in, 5 git commit failed (hook failure),
      6 nothing to commit, 7 leftover .probes/ in repo root.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_COMMIT_NEXT = {
    2: "fix the call as the error or usage above says (repo-root-relative paths, subject ≤72 chars, git add new --only files first), then retry",
    3: "git restore --staged the paths above, remove those stray changes, then retry",
    4: "stop and report: a gate or hook staged the paths above, so the commit was undone",
    5: "fix what the hook reported above (`<tool>: not found`: install the project's locked dependencies), re-stage, then retry",
    6: "stage the task's files with git add, then retry; if nothing changed, skip this commit",
    7: "remove leftover .probes/ (rm -rf .probes), then retry",
}


def _normalize_allowed(raw_paths: list[str], only: bool) -> list[str]:
    allowed: list[str] = []
    for raw in raw_paths:
        a = raw
        while a.startswith("./"):
            a = a[2:]
        wrapped = f"/{a}/"
        if wrapped.startswith("//") or "/../" in wrapped or "/./" in wrapped:
            raise BsError(2, f"bs commit: allowed paths must be repo-root-relative: {raw}", _COMMIT_NEXT[2])
        if only and a.endswith("/"):
            raise BsError(
                2,
                f"bs commit: --only takes file paths, not directory prefixes: {raw}",
                _COMMIT_NEXT[2],
            )
        allowed.append(a)
    return allowed


def _is_allowed_path(path: str, allowed: list[str]) -> bool:
    for a in allowed:
        if path == a:
            return True
        if a.endswith("/") and path.startswith(a):
            return True
    return False


def commit_files(
    top: str,
    msgs: list[str],
    allowed_paths: list[str],
    only: bool = False,
    exclude_hook: str = "test",
) -> str:
    """Core commit logic shared by `bs commit` and `bs plan branch`. Returns short SHA."""
    if not msgs or not allowed_paths:
        raise BsError(2, _COMMIT_USAGE, _COMMIT_NEXT[2])

    subject = msgs[0].split("\n", 1)[0]
    if len(subject) > 72:
        raise BsError(
            2,
            f"bs commit: subject is {len(subject)} chars; keep it ≤72 (shorten the summary): {subject}",
            _COMMIT_NEXT[2],
        )

    allowed = _normalize_allowed(allowed_paths, only)

    if os.path.lexists(os.path.join(top, ".probes")):
        raise BsError(7, "bs commit: leftover .probes/ in repo root (nothing committed)", _COMMIT_NEXT[7])

    had_head = has_ref("HEAD", top)

    if only:
        for a in allowed:
            in_index = run_git(["--literal-pathspecs", "ls-files", "--error-unmatch", "--", a], cwd=top).returncode == 0
            in_head = had_head and run_git(["cat-file", "-e", f"HEAD:{a}"], cwd=top).returncode == 0
            if not (in_index or in_head):
                raise BsError(
                    2,
                    f"bs commit: --only path is not known to git (git add new files first): {a}",
                    _COMMIT_NEXT[2],
                )
        if had_head and run_git(["--literal-pathspecs", "diff", "--quiet", "HEAD", "--", *allowed], cwd=top).returncode == 0:
            raise BsError(6, "bs commit: nothing to commit: the given paths match HEAD", _COMMIT_NEXT[6])
    else:
        if run_git(["diff", "--cached", "--quiet"], cwd=top).returncode == 0:
            raise BsError(6, "bs commit: nothing to commit: nothing is staged", _COMMIT_NEXT[6])
        cached_raw = run_git(["diff", "--cached", "--name-only", "--no-renames", "-z"], cwd=top, text=False).stdout
        stray = [
            p.decode("utf-8", errors="surrogateescape")
            for p in cached_raw.split(b"\x00")
            if p and not _is_allowed_path(p.decode("utf-8", errors="surrogateescape"), allowed)
        ]
        if stray:
            msg = "bs commit: staged paths outside the allowed list (nothing committed):\n" + "\n".join(stray)
            raise BsError(3, msg, _COMMIT_NEXT[3])

    commit_env: dict[str, str] | None = None
    if exclude_hook:
        existing = os.environ.get("LEFTHOOK_EXCLUDE", "")
        val = f"{existing},{exclude_hook}" if existing else exclude_hook
        commit_env = {"LEFTHOOK_EXCLUDE": val}

    msg_args: list[str] = []
    for m in msgs:
        msg_args.extend(["-m", m])

    if only:
        res = run_git(["--literal-pathspecs", "commit", "-q", "--only", *msg_args, "--", *allowed], cwd=top, env=commit_env)
    else:
        res = run_git(["commit", "-q", *msg_args], cwd=top, env=commit_env)

    if res.returncode != 0:
        err_detail = "\n".join(part for part in (res.stderr.strip(), res.stdout.strip()) if part)
        raise BsError(5, err_detail, _COMMIT_NEXT[5])

    committed_raw = run_git(
        ["diff-tree", "--root", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", "HEAD"],
        cwd=top,
        text=False,
    ).stdout
    stray_committed = [
        p.decode("utf-8", errors="surrogateescape")
        for p in committed_raw.split(b"\x00")
        if p and not _is_allowed_path(p.decode("utf-8", errors="surrogateescape"), allowed)
    ]
    if stray_committed:
        if had_head:
            run_git(["reset", "-q", "--soft", "HEAD~1"], cwd=top)
        else:
            run_git(["update-ref", "-d", "HEAD"], cwd=top)
        msg = (
            "bs commit: the commit picked up paths outside the allowed list (a gate or hook staged them); commit undone:\n"
            + "\n".join(stray_committed)
        )
        raise BsError(4, msg, _COMMIT_NEXT[4])

    if only:
        run_git(["--literal-pathspecs", "reset", "-q", "--", *allowed], cwd=top)

    return run_git(["rev-parse", "--short", "HEAD"], cwd=top).stdout.strip()


# ---------------------------------------------------------------------------
# branch
# ---------------------------------------------------------------------------

_BRANCH_USAGE = """\
Usage: bs branch create <type>/<task-slug> [--base <branch>] [--local]
  create    Create and check out a clean <type>/<task-slug> working branch
            (types: feat, fix, chore, docs, refactor, test, perf, ci, build).
  --base    Base branch to branch from (default: current main/master/release or origin HEAD)
  --local   Branch from local <base> instead of fetching/branching from origin/<base>
Prints KEY=value lines: BRANCH, BASE, FROM.
Exit: 0 ok, 2 usage/invalid branch/already exists/wrong ref, 3 git failed, 5 dirty tree.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_BRANCH_NEXT = {
    2: "fix the call (bs branch create <type>/<task-slug> [--base <branch>] [--local]), then retry",
    3: "git operation failed (error above): inspect origin/network state and retry",
    5: "stop and report the dirty paths above (never stash, discard, or commit them)",
}

_BRANCH_NAME_RE = re.compile(r"^(feat|fix|chore|docs|refactor|test|perf|ci|build)/[a-z0-9][a-z0-9._-]*$")


def _ensure_clean_tree(top: str, prefix: str, next_action: str) -> None:
    dirty = run_git(["status", "--porcelain"], cwd=top).stdout.rstrip("\n")
    if dirty:
        raise BsError(5, f"{dirty}\n{prefix}: working tree is not clean", next_action)
    if os.path.lexists(os.path.join(top, ".probes")):
        raise BsError(
            5,
            f"?? .probes/\n{prefix}: leftover .probes/ in working tree (hidden by git info/exclude)",
            "remove .probes/ (rm -rf .probes) or stop if it holds user work, then retry",
        )


def _resolve_branch_base(top: str) -> str:
    current = run_git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=top).stdout.strip()
    if current in ("main", "master") or re.match(r"^v[0-9]", current) or current.startswith("release/"):
        return current
    sym = run_git(["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"], cwd=top).stdout.strip()
    if sym.startswith("origin/"):
        return sym[len("origin/") :]
    for cand in ("main", "master"):
        if has_ref(f"refs/remotes/origin/{cand}", top) or has_ref(f"refs/heads/{cand}", top):
            return cand
    raise BsError(
        2,
        "bs branch create: cannot resolve default base branch",
        "pass --base <branch> explicitly and retry",
    )


def cmd_branch(args: list[str], json_mode: bool = False) -> int:
    if len(args) < 2 or args[0] != "create" or args[1] in ("-h", "--help") or args[1].startswith("-"):
        raise BsError(2, _BRANCH_USAGE, _BRANCH_NEXT[2])

    branch = args[1]
    base = ""
    local = False
    i = 2
    while i < len(args):
        arg = args[i]
        if arg == "--base":
            if i + 1 >= len(args) or not args[i + 1]:
                raise BsError(2, _BRANCH_USAGE, _BRANCH_NEXT[2])
            base = args[i + 1]
            i += 2
        elif arg == "--local":
            local = True
            i += 1
        elif arg in ("-h", "--help"):
            raise BsError(2, _BRANCH_USAGE, _BRANCH_NEXT[2])
        else:
            raise BsError(2, _BRANCH_USAGE, _BRANCH_NEXT[2])

    if not _BRANCH_NAME_RE.match(branch) or run_git(["check-ref-format", "--branch", branch]).returncode != 0:
        raise BsError(
            2,
            f"bs branch create: invalid working branch name '{branch}' (expected <type>/<task-slug>)",
            _BRANCH_NEXT[2],
        )

    top = repo_root(prefix="bs branch create", next_action=_BRANCH_NEXT[2])
    _ensure_clean_tree(top, "bs branch create", _BRANCH_NEXT[5])

    if not base:
        base = _resolve_branch_base(top)
    if branch == base:
        raise BsError(2, f"bs branch create: branch '{branch}' must differ from base '{base}'", _BRANCH_NEXT[2])

    if run_git(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=top).returncode == 0:
        raise BsError(
            2,
            f"bs branch create: branch '{branch}' already exists locally",
            f"check out '{branch}' to resume or pick a new <type>/<task-slug> name",
        )

    if local:
        if has_ref(base, top):
            from_ref = base
        elif has_ref(f"origin/{base}", top):
            from_ref = f"origin/{base}"
        else:
            raise BsError(2, f"bs branch create: base ref '{base}' not found", _BRANCH_NEXT[2])
    else:
        if run_git(["fetch", "-q", "origin"], cwd=top).returncode != 0:
            raise BsError(3, "bs branch create: git fetch origin failed", _BRANCH_NEXT[3])
        if not has_ref(f"origin/{base}", top):
            raise BsError(2, f"bs branch create: origin/{base} not found", _BRANCH_NEXT[2])
        from_ref = f"origin/{base}"

    res = run_git(["checkout", "-q", "--no-track", "-b", branch, from_ref], cwd=top)
    if res.returncode != 0:
        err = res.stderr.strip()
        if "already used by worktree" in err:
            raise BsError(
                2,
                f"{err}\nbs branch create: {branch} is already checked out in another worktree",
                "stop and inspect the linked worktree before switching",
            )
        raise BsError(3, err or f"bs branch create: git checkout -b {branch} failed", _BRANCH_NEXT[3])

    if json_mode:
        print_json({"branch": branch, "base": base, "from_ref": from_ref})
    else:
        print(f"BRANCH={branch}\nBASE={base}\nFROM={from_ref}")
    return 0


def cmd_commit(args: list[str], json_mode: bool = False) -> int:
    only = False
    hook = "test"
    msgs: list[str] = []
    paths: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--only":
            only = True
            i += 1
        elif arg == "--exclude-hook":
            if i + 1 >= len(args):
                raise BsError(2, _COMMIT_USAGE, _COMMIT_NEXT[2])
            hook = args[i + 1]
            i += 2
        elif arg == "-m":
            if i + 1 >= len(args):
                raise BsError(2, _COMMIT_USAGE, _COMMIT_NEXT[2])
            msgs.append(args[i + 1])
            i += 2
        elif arg == "--":
            paths = args[i + 1 :]
            break
        else:
            raise BsError(2, _COMMIT_USAGE, _COMMIT_NEXT[2])

    if not msgs or not paths:
        raise BsError(2, _COMMIT_USAGE, _COMMIT_NEXT[2])

    top = repo_root(prefix="bs commit", next_action=_COMMIT_NEXT[2])
    sha = commit_files(top, msgs, paths, only=only, exclude_hook=hook)
    if json_mode:
        print_json({"sha": sha})
    else:
        print(sha)
    return 0


# ---------------------------------------------------------------------------
# worktree
# ---------------------------------------------------------------------------

_WORKTREE_USAGE = """\
Usage: bs worktree add <ref> [<label>]
       bs worktree remove <dir>
  add      check <ref> out detached in a new directory under ${TMPDIR:-/tmp} (named
           bs-<label>.XXXXXX, default label "worktree") and print its path
  remove   remove that worktree and prune it; refuses anything but a linked worktree of this
           repo (the main checkout, a plain directory, another repo's worktree)
Exit: 0 ok, 2 usage, not a repo, unknown ref, not a linked worktree, 3 git worktree failed
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_WORKTREE_NEXT = {
    2: "fix the call as the error above says (a known ref; remove only a linked worktree this helper added), then retry",
    3: "git worktree failed (error above): run git worktree prune and retry once; if it fails again, stop and report the error",
}


def _real_git_dir(path: str, opt: str) -> str | None:
    if not os.path.isdir(path):
        return None
    res = run_git(["rev-parse", opt], cwd=path)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    raw = res.stdout.strip()
    if not os.path.isabs(raw):
        raw = os.path.join(path, raw)
    return os.path.realpath(raw)


def worktree_add(top: str, ref: str, label: str = "worktree") -> str:
    if not label or not re.fullmatch(r"[A-Za-z0-9._-]+", label):
        raise BsError(2, _WORKTREE_USAGE, _WORKTREE_NEXT[2])
    sha_res = run_git(["rev-parse", "-q", "--verify", f"{ref}^{{commit}}"], cwd=top)
    if sha_res.returncode != 0:
        raise BsError(2, f"bs worktree: unknown ref: {ref}", _WORKTREE_NEXT[2])
    sha = sha_res.stdout.strip()
    run_git(["worktree", "prune"], cwd=top)
    wt = tempfile.mkdtemp(prefix=f"bs-{label}.")
    res = run_git(["worktree", "add", "-q", "--detach", wt, sha], cwd=top)
    if res.returncode != 0:
        shutil.rmtree(wt, ignore_errors=True)
        raise BsError(3, res.stderr.strip() or "bs worktree: git worktree add failed", _WORKTREE_NEXT[3])
    return wt


def worktree_remove(top: str, wt_dir: str) -> None:
    common = _real_git_dir(top, "--git-common-dir")
    wt_git = _real_git_dir(wt_dir, "--git-dir")
    wt_common = _real_git_dir(wt_dir, "--git-common-dir")
    if not common or not wt_git or wt_git == common or wt_common != common:
        raise BsError(2, f"bs worktree: not a linked worktree of this repo: {wt_dir}", _WORKTREE_NEXT[2])
    res = run_git(["worktree", "remove", "--force", wt_dir], cwd=top)
    if res.returncode != 0:
        raise BsError(3, res.stderr.strip() or f"bs worktree: failed to remove {wt_dir}", _WORKTREE_NEXT[3])
    run_git(["worktree", "prune"], cwd=top)


def cmd_worktree(args: list[str], json_mode: bool = False) -> int:
    if len(args) < 2 or args[0] in ("-h", "--help"):
        raise BsError(2, _WORKTREE_USAGE, _WORKTREE_NEXT[2])
    top = repo_root(prefix="bs worktree", next_action=_WORKTREE_NEXT[2])
    sub = args[0]
    if sub == "add":
        if len(args) > 3:
            raise BsError(2, _WORKTREE_USAGE, _WORKTREE_NEXT[2])
        ref = args[1]
        label = args[2] if len(args) == 3 else "worktree"
        wt = worktree_add(top, ref, label)
        if json_mode:
            print_json({"workdir": wt})
        else:
            print(wt)
        return 0
    if sub == "remove":
        if len(args) != 2:
            raise BsError(2, _WORKTREE_USAGE, _WORKTREE_NEXT[2])
        worktree_remove(top, args[1])
        if json_mode:
            print_json({"removed": args[1]})
        return 0
    raise BsError(2, _WORKTREE_USAGE, _WORKTREE_NEXT[2])


# ---------------------------------------------------------------------------
# diff: target | cleanup
# ---------------------------------------------------------------------------

_DIFF_USAGE = """\
Usage: bs diff target [<branch> | <base>...<head> | #<N> | <PR URL>]
       bs diff cleanup <pr-workdir> <N>
Prints "KEY value" lines: BASE, DIFF (command to run in WORKDIR), WORKDIR, optional NOTE and PR,
then UNTRACKED per new file to read in full ("UNTRACKED none" if there are none).
Exit: 0 ok, 2 usage, not a repo, no commits, unknown ref, 3 gh, fetch, or worktree failed
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_DIFF_NEXT_DIFF = {
    2: "fix the target as the error above says (an existing branch, <base>...<head>, #N, or PR URL, inside a repo with commits), then retry",
    3: "gh, git fetch, or the PR worktree failed (error above): retry once; if it fails again, stop and report the error",
}
_DIFF_NEXT_CLEANUP = {
    2: "fix the call as the error above says (bs diff cleanup <pr-workdir> <N>, with the WORKDIR and PR it printed), then retry",
    3: _DIFF_NEXT_DIFF[3],
}


def resolve_diff_target(top: str, target: str = "") -> dict[str, Any]:
    """Resolve BASE, DIFF, WORKDIR, optional NOTE/PR, and UNTRACKED list."""
    if not has_ref("HEAD", top):
        raise BsError(2, "bs diff: no commits yet", _DIFF_NEXT_DIFF[2])

    pr_match = re.fullmatch(r"#(\d+)", target) or re.match(r"^https?://.+/pull/(\d+)(?:[/?#].*)?$", target)
    if target and pr_match:
        pr_num = pr_match.group(1)
        pr_arg = pr_num if target.startswith("#") else target
        gh_res = run_gh(
            ["pr", "view", pr_arg, "--json", "baseRefName,headRefOid"],
            cwd=top,
            missing_code=3,
            missing_next=_DIFF_NEXT_DIFF[3],
        )
        if gh_res.returncode != 0 or not gh_res.stdout.strip():
            raise BsError(3, gh_res.stderr.strip() or f"bs diff: gh pr view failed for {pr_arg}", _DIFF_NEXT_DIFF[3])
        try:
            pr_info = json.loads(gh_res.stdout)
            base, head = str(pr_info["baseRefName"]), str(pr_info["headRefOid"])
        except (ValueError, TypeError, KeyError) as exc:
            raise BsError(3, f"bs diff: unexpected gh output: {gh_res.stdout.strip()}", _DIFF_NEXT_DIFF[3]) from exc
        if not base or not head:
            raise BsError(3, f"bs diff: unexpected gh output: {gh_res.stdout.strip()}", _DIFF_NEXT_DIFF[3])
        fetch_res = run_git(["fetch", "-q", "origin", base, f"+refs/pull/{pr_num}/head:refs/bs-review/pr-{pr_num}"], cwd=top)
        if fetch_res.returncode != 0:
            raise BsError(3, fetch_res.stderr.strip() or "bs diff: git fetch failed", _DIFF_NEXT_DIFF[3])
        try:
            wt = worktree_add(top, head, f"review-pr-{pr_num}")
        except BsError as exc:
            raise BsError(3 if exc.code != 3 else exc.code, exc.message, _DIFF_NEXT_DIFF[3]) from exc
        return {
            "BASE": f"origin/{base}",
            "DIFF": f"git diff origin/{base}...HEAD",
            "WORKDIR": wt,
            "PR": pr_num,
            "UNTRACKED": [],
        }

    if target and "..." in target:
        left, right = target.split("...", 1)
        if not (has_ref(left, top) and has_ref(right, top)):
            raise BsError(2, f"bs diff: unknown range: {target}", _DIFF_NEXT_DIFF[2])
        return {"BASE": left, "DIFF": f"git diff {target}", "WORKDIR": top, "UNTRACKED": []}

    if target:
        if not has_ref(target, top):
            raise BsError(2, f"bs diff: unknown branch: {target}", _DIFF_NEXT_DIFF[2])
        return {"BASE": target, "DIFF": f"git diff {target}...HEAD", "WORKDIR": top, "UNTRACKED": []}

    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=top).stdout.strip()
    sym = run_git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], cwd=top)
    default = sym.stdout.strip()[len("origin/") :] if sym.returncode == 0 and sym.stdout.strip().startswith("origin/") else ""
    if not default:
        for b in ("main", "master"):
            if has_ref(f"refs/heads/{b}", top) or has_ref(f"refs/remotes/origin/{b}", top):
                default = b
                break

    if default and current != default:
        ref = f"origin/{default}" if has_ref(f"refs/remotes/origin/{default}", top) else default
    elif has_ref("@{upstream}", top):
        ref = "@{upstream}"
    else:
        ref = "HEAD"

    if not has_ref(ref, top):
        ref = "HEAD"

    base = run_git(["merge-base", ref, "HEAD"], cwd=top).stdout.strip()
    untracked_out = run_git(["-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard"], cwd=top).stdout
    untracked = [ln for ln in untracked_out.splitlines() if ln]

    quiet = run_git(["diff", "--quiet", base], cwd=top).returncode == 0
    if not untracked and quiet:
        if has_ref("HEAD~1", top):
            base = run_git(["rev-parse", "HEAD~1"], cwd=top).stdout.strip()
        else:
            base = run_git(["hash-object", "-t", "tree", "/dev/null"], cwd=top).stdout.strip()
        return {
            "BASE": base,
            "DIFF": f"git diff {base} HEAD",
            "WORKDIR": top,
            "NOTE": "last-commit",
            "UNTRACKED": [],
        }

    return {"BASE": base, "DIFF": f"git diff {base}", "WORKDIR": top, "UNTRACKED": untracked}


def cmd_diff(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] in ("-h", "--help"):
        raise BsError(2, _DIFF_USAGE, _DIFF_NEXT_DIFF[2])
    sub = args[0]
    rest = args[1:]

    if sub == "cleanup":
        if len(rest) != 2:
            raise BsError(2, _DIFF_USAGE, _DIFF_NEXT_CLEANUP[2])
        top = repo_root(prefix="bs diff", next_action=_DIFF_NEXT_CLEANUP[2])
        wt_dir, pr_num = rest
        try:
            worktree_remove(top, wt_dir)
        except BsError as exc:
            raise BsError(exc.code, exc.message, _DIFF_NEXT_CLEANUP.get(exc.code, _DIFF_NEXT_CLEANUP[3])) from exc
        run_git(["update-ref", "-d", f"refs/bs-review/pr-{pr_num}"], cwd=top)
        if json_mode:
            print_json({"cleaned": wt_dir, "pr": pr_num})
        return 0

    if sub == "target":
        if len(rest) > 1:
            raise BsError(2, _DIFF_USAGE, _DIFF_NEXT_DIFF[2])
        top = repo_root(prefix="bs diff", next_action=_DIFF_NEXT_DIFF[2])
        info = resolve_diff_target(top, rest[0] if rest else "")
        if json_mode:
            print_json(info)
        else:
            lines = [f"BASE {info['BASE']}", f"DIFF {info['DIFF']}", f"WORKDIR {info['WORKDIR']}"]
            if "NOTE" in info:
                lines.append(f"NOTE {info['NOTE']}")
            if "PR" in info:
                lines.append(f"PR {info['PR']}")
            if info["UNTRACKED"]:
                lines.extend(f"UNTRACKED {p}" for p in info["UNTRACKED"])
            else:
                lines.append("UNTRACKED none")
            print("\n".join(lines))
        return 0

    raise BsError(2, _DIFF_USAGE, _DIFF_NEXT_DIFF[2])


# ---------------------------------------------------------------------------
# verify: commits | mark-gated
# ---------------------------------------------------------------------------

_VERIFY_USAGE = """\
Usage: bs verify commits --branch <working-branch> --base <base-branch> --role <implementer|fixer> [options]
       bs verify mark-gated --branch <working-branch>  (records orchestrator gate pass for HEAD)
  --branch <name>       Expected current branch (HEAD)
  --base <branch>       Base branch (checked as origin/<branch>, or literal ref if it already exists)
  --role <role>         implementer | fixer
  --since <sha>         Commit SHA before Defect Fixer ran (required for Docs gate when branch has >1 commit)
  --gate-line <line>    Last line of the subagent's reply (Full gate: ... or Docs gate: ...)
  --unconfirmed         Set when the reply says elsewhere a Full-gate command did not run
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
    line = re.sub(r"^\*\*((?:Full|Docs) gate)(?::\*\*|\*\*:)\s*", r"\1: ", line)
    m = re.fullmatch(r"\*\*(.+)\*\*", line)
    if m:
        line = m.group(1)
    m = re.fullmatch(r"`(.+)`", line)
    if m:
        line = m.group(1)
    line = re.sub(r"^((?:Full|Docs) gate):\s+`(.+)`$", r"\1: \2", line)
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

    if sub == "mark-gated":
        branch = ""
        i = 0
        while i < len(rest):
            if rest[i] == "--branch" and i + 1 < len(rest):
                branch = rest[i + 1]
                i += 2
            else:
                raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)
        if not branch:
            raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)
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

    if sub != "commits":
        raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)

    branch = base = role = since = gate_line = ""
    unconfirmed = False
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in ("--branch", "--base", "--role", "--since", "--gate-line"):
            if i + 1 >= len(rest):
                raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)
            val = rest[i + 1]
            if arg == "--branch":
                branch = val
            elif arg == "--base":
                base = val
            elif arg == "--role":
                role = val
            elif arg == "--since":
                since = val
            elif arg == "--gate-line":
                gate_line = val
            i += 2
        elif arg == "--unconfirmed":
            unconfirmed = True
            i += 1
        elif arg in ("-h", "--help"):
            raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)
        else:
            raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)

    if not branch or not base or role not in ("implementer", "fixer"):
        raise BsError(2, _VERIFY_USAGE, _VERIFY_NEXT_USAGE)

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
