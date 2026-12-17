"""Shared test harness: sandboxed git repos, a `bs` runner that checks the tree is left alone, and a fake gh."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from dataclasses import dataclass

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI_DIR = os.path.join(REPO_DIR, "cli")
BS = os.path.join(CLI_DIR, "bs")

# Isolate git from the user's config (hooks path, signing, identity).
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
UNSET_ENV = ("LEFTHOOK_EXCLUDE", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "BS_MODELS_ENV", "BS_FLOWS_DIR", "BS_ROLES_DIR")

# Fake gh, driven by files in $FAKE_GH:
#   calls                       every invocation, one per line
#   pr-view.err                 pr view prints it and exits 1
#   pr-<branch>.json            PR JSON for a branch ("/" -> "_"), else pr-view.json; missing -> "no pull requests found"
#   pr-edit.rc / pr-ready.rc    exit code for pr edit / pr ready; pr edit also copies the body to pr-edit.body
#   pr-checks[.<n>].out/.rc     stderr and exit code of the n-th `pr checks --watch` (else the unnumbered files)
#   pr-checks.json              `pr checks --json` output (missing -> exit 1)
FAKE_GH_SCRIPT = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ.get("FAKE_GH") or __FAKE_DIR__
args = sys.argv[1:]
with open(os.path.join(d, "calls"), "a", encoding="utf-8") as f:
    f.write(" ".join(args) + "\n")

def path(name):
    return os.path.join(d, name)

def read(name):
    with open(path(name), encoding="utf-8") as f:
        return f.read()

def opt(flag):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else ""

def pr_file():
    branch = args[2] if len(args) > 2 and not args[2].startswith("-") else ""
    own = path("pr-%s.json" % branch.replace("/", "_"))
    return own if branch and os.path.exists(own) else path("pr-view.json")

def update(fn):
    p = pr_file()
    if os.path.exists(p):
        data = json.load(open(p, encoding="utf-8"))
        fn(data)
        json.dump(data, open(p, "w", encoding="utf-8"))

def body_arg():
    return read_file(opt("--body-file")) if "--body-file" in args else opt("--body")

def read_file(p):
    with open(p, encoding="utf-8") as f:
        return f.read()

def rc(name):
    return int(read(name).strip()) if os.path.exists(path(name)) else None

sub = args[1] if len(args) > 1 and args[0] == "pr" else ""
if sub == "view":
    if os.path.exists(path("pr-view.err")):
        sys.stderr.write(read("pr-view.err"))
        sys.exit(1)
    p = pr_file()
    if not os.path.exists(p):
        sys.stderr.write("no pull requests found for branch\n")
        sys.exit(1)
    sys.stdout.write(read_file(p).rstrip("\n") + "\n")
elif sub == "edit":
    if rc("pr-edit.rc") is not None:
        sys.stderr.write("fake gh: pr edit failed\n")
        sys.exit(rc("pr-edit.rc"))
    body = body_arg()
    with open(path("pr-edit.body"), "w", encoding="utf-8") as f:
        f.write(body)
    update(lambda data: data.__setitem__("body", body))
elif sub == "ready":
    if rc("pr-ready.rc") is not None:
        sys.stderr.write("fake gh: pr ready failed\n")
        sys.exit(rc("pr-ready.rc"))
    update(lambda data: data.__setitem__("isDraft", False))
elif sub == "merge":
    update(lambda data: data.update(state="MERGED", isDraft=False))
elif sub == "create":
    head = opt("--head") or "HEAD"
    with open(path("pr-%s.json" % head.replace("/", "_")), "w", encoding="utf-8") as f:
        json.dump({"state": "OPEN", "isDraft": "--draft" in args, "baseRefName": opt("--base") or "main",
                   "body": body_arg(), "commits": []}, f)
    print("https://github.com/test/repo/pull/1")
elif sub == "comment":
    with open(path("comments.log"), "a", encoding="utf-8") as f:
        f.write(body_arg() + "\n---\n")
elif sub == "checks" and "--json" in args:
    if not os.path.exists(path("pr-checks.json")):
        sys.stderr.write("no pull requests found\n")
        sys.exit(1)
    sys.stdout.write(read("pr-checks.json"))
elif sub == "checks":
    n = (rc("pr-checks.count") or 0) + 1
    with open(path("pr-checks.count"), "w") as f:
        f.write(str(n))
    for name in ("pr-checks.%d.out" % n, "pr-checks.out"):
        if os.path.exists(path(name)):
            sys.stderr.write(read(name))
            break
    for name in ("pr-checks.%d.rc" % n, "pr-checks.rc"):
        if rc(name) is not None:
            sys.exit(rc(name))
else:
    sys.stderr.write("fake gh: unexpected call: %s\n" % " ".join(args))
    sys.exit(64)
'''


def write_fake_gh(bin_dir: str, fake_dir: str = "") -> str:
    """Write the fake gh into bin_dir and return its path; fake_dir is used when $FAKE_GH is unset."""
    os.makedirs(bin_dir, exist_ok=True)
    if fake_dir:
        os.makedirs(fake_dir, exist_ok=True)
    gh = os.path.join(bin_dir, "gh")
    with open(gh, "w", encoding="utf-8") as f:
        f.write(FAKE_GH_SCRIPT.replace("__FAKE_DIR__", repr(fake_dir)))
    os.chmod(gh, os.stat(gh).st_mode | stat.S_IXUSR)
    return gh


def tree_hash(top: str) -> str:
    """Content + exec-bit fingerprint of a work tree (anything named .git excluded; dirs and links by name)."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(root, d))]):
            if name == ".git":
                continue
            p = os.path.join(root, name)
            rel = os.path.relpath(p, top)
            if os.path.isfile(p) and not os.path.islink(p):
                with open(p, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                h.update(f"{rel} {os.access(p, os.X_OK)} {digest}\n".encode())
            else:
                h.update(f"{rel} other {os.readlink(p) if os.path.islink(p) else ''}\n".encode())
        for d in dirs:
            h.update(f"{os.path.relpath(os.path.join(root, d), top)} dir\n".encode())
    return h.hexdigest()


@dataclass
class Result:
    code: int
    out: str
    err: str

    def field(self, key: str, sep: str = "=") -> str:
        """First value of a `KEY<sep>value` line on stdout, or ""."""
        values = self.fields(key, sep)
        return values[0] if values else ""

    def fields(self, key: str, sep: str = "=") -> list[str]:
        prefix = key + sep
        return [ln[len(prefix) :] for ln in self.out.splitlines() if ln.startswith(prefix)]

    @property
    def next_line(self) -> str:
        lines = self.err.rstrip("\n").splitlines()
        return lines[-1] if lines else ""


class BsTestCase(unittest.TestCase):
    """A sandbox dir, a fake gh on PATH, and helpers to build repos and run bs."""

    def setUp(self) -> None:
        self.sandbox = os.path.realpath(tempfile.mkdtemp(prefix="bs-test."))
        self.addCleanup(shutil.rmtree, self.sandbox, True)
        self.fake = os.path.join(self.sandbox, "fake-gh")
        os.makedirs(self.fake)
        bin_dir = os.path.join(self.sandbox, "bin")
        write_fake_gh(bin_dir)
        self.env = {k: v for k, v in os.environ.items() if k not in UNSET_ENV}
        self.env.update(GIT_ENV)
        self.env.update(
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            FAKE_GH=self.fake,
            XDG_STATE_HOME=os.path.join(self.sandbox, "state"),
            # bs reads the user's models.env on every run; keep the real one out of the tests.
            XDG_CONFIG_HOME=os.path.join(self.sandbox, "config"),
            BS_PR_CI_POLL_INTERVAL="0",
            BS_PR_CI_POLL_LIMIT="3",
        )

    # -- paths and files -----------------------------------------------------

    def mkdtemp(self, prefix: str = "dir.") -> str:
        return tempfile.mkdtemp(prefix=prefix, dir=self.sandbox)

    def write(self, path: str, content: str, mode: int | None = None) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        if mode is not None:
            os.chmod(path, mode)
        return path

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    # -- git -----------------------------------------------------------------

    def git(self, repo: str, *args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
        res = subprocess.run(["git", "-C", repo, *args], env={**self.env, **(env or {})}, text=True, capture_output=True)
        if check:
            self.assertEqual(res.returncode, 0, f"git {' '.join(args)} failed: {res.stderr}")
        return res.stdout.strip()

    def git_input(self, repo: str, data: str, *args: str) -> str:
        res = subprocess.run(["git", "-C", repo, *args], input=data, env=self.env, text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, f"git {' '.join(args)} failed: {res.stderr}")
        return res.stdout.strip()

    def new_repo(self, empty: bool = False, branch: str = "") -> str:
        r = self.mkdtemp("repo.")
        self.git(r, "init", "-q")
        if branch:
            self.git(r, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        if not empty:
            self.write(os.path.join(r, "base.txt"), "base\n")
            self.git(r, "add", "base.txt")
            self.git(r, "commit", "-q", "-m", "init")
        return r

    def commit_file(self, repo: str, rel: str, content: str, message: str) -> str:
        self.write(os.path.join(repo, rel), content)
        self.git(repo, "add", rel)
        self.git(repo, "commit", "-q", "-m", message)
        return self.git(repo, "rev-parse", "HEAD")

    def head(self, repo: str) -> str:
        return self.git(repo, "rev-parse", "-q", "--verify", "HEAD", check=False) or "none"

    def index_hash(self, repo: str) -> str:
        return self.git(repo, "ls-files", "-s")

    def add_hook(self, repo: str, body: str) -> None:
        self.write(os.path.join(repo, ".git", "hooks", "pre-commit"), f"#!/bin/sh\n{body}\n", 0o755)

    # -- bs ------------------------------------------------------------------

    def run_bs(self, cwd: str, *args: str, env: dict[str, str] | None = None, check_tree: bool = True, argv0: list[str] | None = None) -> Result:
        """Run bs from cwd; when cwd is in a repo, fail the test if the call changed the work tree."""
        top = ""
        if check_tree:
            res = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], env=self.env, text=True, capture_output=True)
            top = res.stdout.strip() if res.returncode == 0 else ""
        before = tree_hash(top) if top else ""
        proc = subprocess.run(
            [*(argv0 or [BS]), *args], cwd=cwd, env={**self.env, **(env or {})}, text=True, capture_output=True
        )
        if top:
            self.assertEqual(tree_hash(top), before, f"working tree changed by: bs {' '.join(args)}")
        return Result(proc.returncode, proc.stdout.rstrip("\n"), proc.stderr)

    def assertCode(self, res: Result, code: int) -> None:
        self.assertEqual(res.code, code, f"exit {res.code}, want {code}; stderr: {res.err[-500:]}")

    def assertNext(self, res: Result, text: str) -> None:
        self.assertTrue(res.next_line.startswith("next: ") and text in res.next_line, f"last stderr line: {res.next_line!r}")

    def assertNoTraceback(self, res: Result) -> None:
        self.assertNotIn("Traceback", res.err)

    # -- fake gh -------------------------------------------------------------

    def gh_reset(self) -> None:
        shutil.rmtree(self.fake)
        os.makedirs(self.fake)

    def gh_file(self, name: str, content: str) -> None:
        self.write(os.path.join(self.fake, name), content)

    def gh_json(self, name: str, data: object) -> None:
        self.gh_file(name, json.dumps(data) + "\n")

    def gh_calls(self, prefix: str) -> int:
        calls = os.path.join(self.fake, "calls")
        if not os.path.exists(calls):
            return 0
        return sum(1 for ln in self.read(calls).splitlines() if ln.startswith(prefix))

    def gh_body(self) -> str:
        return self.read(os.path.join(self.fake, "pr-edit.body"))
