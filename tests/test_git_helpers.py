"""bs tree / commit / worktree / diff / verify / gate against throwaway repos. Every call must leave the tree unchanged."""

from __future__ import annotations

import os
import re
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import BsTestCase  # noqa: E402


class TreeTests(BsTestCase):
    def hash(self, cwd: str) -> str:
        res = self.run_bs(cwd, "tree", "hash")
        self.assertCode(res, 0)
        return res.out

    def dirty(self, cwd: str) -> str:
        res = self.run_bs(cwd, "tree", "dirty")
        self.assertCode(res, 0)
        return res.out

    def test_probes(self) -> None:
        r = self.new_repo()
        exclude = os.path.join(r, ".git", "info", "exclude")
        self.write(exclude, "*.log")  # no trailing newline
        res = self.run_bs(r, "tree", "probes", check_tree=False)
        self.assertCode(res, 0)
        self.assertEqual(os.path.realpath(res.out), os.path.realpath(os.path.join(r, ".probes")))
        self.assertTrue(os.path.isdir(res.out))
        self.assertCode(self.run_bs(r, "tree", "probes", check_tree=False), 0)
        self.assertEqual(self.read(exclude), "*.log\n.probes/\n", "appended once, on its own line")
        self.write(os.path.join(r, ".probes", "p.py"), "")
        self.assertEqual(self.dirty(r), "", "hidden from git")

    def test_hash_and_dirty(self) -> None:
        r = self.new_repo()
        h1 = self.hash(r)
        self.assertEqual(self.hash(r), h1)
        self.assertEqual(self.dirty(r), "")

        self.write(os.path.join(r, "sp ace.txt"), "a\n")
        self.write(os.path.join(r, "café.txt"), "a\n")
        self.assertEqual(self.dirty(r), "café.txt\nsp ace.txt", "spaces and UTF-8 names listed literally")
        h2 = self.hash(r)
        self.assertNotEqual(h2, h1, "sees new untracked files")
        self.write(os.path.join(r, "sp ace.txt"), "b\n")
        h3 = self.hash(r)
        self.assertNotEqual(h3, h2, "sees untracked content change")
        os.chmod(os.path.join(r, "sp ace.txt"), 0o755)
        self.assertNotEqual(self.hash(r), h3, "sees untracked exec-bit change")
        os.symlink("a", os.path.join(r, "link"))
        h4 = self.hash(r)
        os.remove(os.path.join(r, "link"))
        os.symlink("b", os.path.join(r, "link"))
        self.assertNotEqual(self.hash(r), h4, "sees untracked symlink retarget")

    def test_unborn_head(self) -> None:
        e = self.new_repo(empty=True)
        self.hash(e)
        self.dirty(e)
        self.write(os.path.join(e, "staged.txt"), "x\n")
        self.git(e, "add", "staged.txt")
        self.write(os.path.join(e, "staged.txt"), "y\n")
        eh1 = self.hash(e)
        self.write(os.path.join(e, "staged.txt"), "z\n")
        self.assertNotEqual(self.hash(e), eh1, "sees unstaged edits")
        self.assertEqual(self.dirty(e), "staged.txt")

    def test_nested_repo_staged_subdir_and_commits(self) -> None:
        r = self.new_repo()
        self.git(r, "init", "-q", "nested")
        self.write(os.path.join(r, "nested", "file.txt"), "one\n")
        n1 = self.hash(r)
        self.write(os.path.join(r, "nested", "file.txt"), "two\n")
        self.assertNotEqual(self.hash(r), n1, "sees changes inside an untracked nested repo")

        r = self.new_repo()
        self.write(os.path.join(r, "base.txt"), "changed\n")
        s1 = self.hash(r)
        self.git(r, "add", "base.txt")
        self.assertNotEqual(self.hash(r), s1, "sees a staged-only change")
        self.write(os.path.join(r, "sub", "untracked.txt"), "u\n")
        self.assertEqual(self.hash(os.path.join(r, "sub")), self.hash(r), "same hash from a subdirectory")
        self.assertEqual(self.dirty(os.path.join(r, "sub")), self.dirty(r), "same root-relative paths from a subdirectory")

        r = self.new_repo()
        c1 = self.hash(r)
        self.git(r, "commit", "-q", "--allow-empty", "-m", "empty")
        self.assertNotEqual(self.hash(r), c1, "sees a new commit on a clean tree")

    def test_excluded_probes_still_count(self) -> None:
        r = self.new_repo()
        self.write(os.path.join(r, ".git", "info", "exclude"), ".probes/\n")
        p1 = self.hash(r)
        self.write(os.path.join(r, ".probes", "repro.sh"), "probe\n")
        p2 = self.hash(r)
        self.assertNotEqual(p2, p1)
        os.chmod(os.path.join(r, ".probes", "repro.sh"), 0o755)
        self.assertNotEqual(self.hash(r), p2, "sees exec-bit change in excluded .probes/")

    def test_baseline(self) -> None:
        r = self.new_repo()
        for name in ("a", "b", "c"):
            self.write(os.path.join(r, f"{name}.txt"), f"{name}\n")
        os.makedirs(os.path.join(r, "d"))
        self.git(r, "add", "a.txt", "b.txt", "c.txt")
        self.git(r, "commit", "-q", "-m", "files")
        self.write(os.path.join(r, "a.txt"), "a2\n")
        self.write(os.path.join(r, "c.txt"), "c2\n")
        paths = ("a.txt", "b.txt", "d", "c.txt")

        def baseline() -> list[str]:
            res = self.run_bs(r, "tree", "baseline", "--", *paths)
            self.assertCode(res, 0)
            return res.out.splitlines()

        def changed(before: list[str], after: list[str]) -> list[int]:
            return [i + 1 for i, (x, y) in enumerate(zip(before, after)) if x != y]

        b0 = baseline()
        self.assertEqual(len(b0), 5, "one line per path plus staged")
        self.assertEqual(b0[2], "non-file d")
        self.write(os.path.join(r, "a.txt"), "a3\n")
        b1 = baseline()
        self.assertEqual(changed(b0, b1), [1], "edited file changes only its line")
        os.remove(os.path.join(r, "b.txt"))
        b2 = baseline()
        self.assertEqual(changed(b1, b2), [2], "deleted file changes only its line")
        self.assertEqual(b2[1], "missing b.txt")
        self.git(r, "add", "c.txt")
        self.assertEqual(changed(b2, baseline()), [5], "staging changes only the staged line")
        self.assertCode(self.run_bs(r, "tree", "baseline"), 2)

    def test_not_a_repo(self) -> None:
        self.assertCode(self.run_bs(self.mkdtemp(), "tree", "hash"), 2)


class CommitTests(BsTestCase):
    def commit(self, cwd: str, *args: str, env: dict[str, str] | None = None):
        return self.run_bs(cwd, "commit", *args, env=env)

    def test_allow_list(self) -> None:
        r = self.new_repo()
        self.write(os.path.join(r, "task.txt"), "t\n")
        self.write(os.path.join(r, "stray.txt"), "s\n")
        self.git(r, "add", "task.txt", "stray.txt")
        h, i = self.head(r), self.index_hash(r)
        res = self.commit(r, "-m", "feat: task", "--", "task.txt")
        self.assertCode(res, 3)
        self.assertEqual((self.head(r), self.index_hash(r)), (h, i), "stray staged path: nothing committed, index untouched")
        self.assertIn("stray.txt", res.err.splitlines())
        self.assertNext(res, "git restore --staged")

        res = self.commit(r, "-m", "feat: task", "-m", "Body explains why.", "--", "task.txt", "stray.txt")
        self.assertCode(res, 0)
        self.assertEqual(res.out, self.git(r, "rev-parse", "--short", "HEAD"))
        self.assertEqual(self.git(r, "log", "-1", "--format=%B").split("\n\n"), ["feat: task", "Body explains why."])

        self.git(r, "mv", "task.txt", "renamed.txt")
        self.assertCode(self.commit(r, "-m", "refactor: rename", "--", "renamed.txt"), 3)
        self.assertCode(self.commit(r, "-m", "refactor: rename", "--", "task.txt", "renamed.txt"), 0)

        self.write(os.path.join(r, "docs", "deep", "guide.md"), "d\n")
        self.git(r, "add", "docs")
        self.assertCode(self.commit(r, "-m", "docs: guide", "--", "docs/"), 0)

        self.write(os.path.join(r, "sub", "f.txt"), "s\n")
        self.git(r, "add", "sub/f.txt")
        self.assertCode(self.commit(os.path.join(r, "sub"), "-m", "feat: sub", "--", "sub/f.txt"), 0)

    def test_hooks(self) -> None:
        r = self.new_repo()
        self.write(os.path.join(r, "extra.txt"), "extra\n")
        self.write(os.path.join(r, "base.txt"), "more\n")
        self.git(r, "add", "base.txt")
        self.add_hook(r, "git add extra.txt")
        h = self.head(r)
        res = self.commit(r, "-m", "feat: base", "--", "base.txt")
        self.assertCode(res, 4)
        self.assertEqual(self.head(r), h, "hook stages an extra file: HEAD restored")
        self.assertIn("extra.txt", res.err.splitlines())
        self.assertNext(res, "stop and report")
        self.assertTrue(self.git(r, "diff", "--cached", "--name-only", "--", "extra.txt"), "index not resynced")
        self.git(r, "reset", "-q", "--", "extra.txt")

        self.add_hook(r, "exit 1")
        h, i = self.head(r), self.index_hash(r)
        self.assertCode(self.commit(r, "-m", "feat: base", "--", "base.txt"), 5)
        self.assertEqual((self.head(r), self.index_hash(r)), (h, i), "failing hook: nothing changed")

        seen = os.path.join(r, ".git", "seen-exclude")
        self.add_hook(r, 'printf "%s" "${LEFTHOOK_EXCLUDE-unset}" > "$(git rev-parse --git-dir)/seen-exclude"')
        self.commit(r, "-m", "feat: base", "--", "base.txt")
        self.assertEqual(self.read(seen), "test", "default excluded hook is test")
        for name, want in (("unit", "unit"), ("", "unset")):
            self.write(os.path.join(r, "base.txt"), f"again {name}\n")
            self.git(r, "add", "base.txt")
            self.assertCode(self.commit(r, "--exclude-hook", name, "-m", "feat: base", "--", "base.txt"), 0)
            self.assertEqual(self.read(seen), want, f"--exclude-hook {name!r}")
        os.remove(os.path.join(r, ".git", "hooks", "pre-commit"))

        h = self.head(r)
        self.assertCode(self.commit(r, "-m", "feat: nothing", "--", "base.txt"), 6)
        self.assertEqual(self.head(r), h)

    def test_first_commit(self) -> None:
        e = self.new_repo(empty=True)
        self.write(os.path.join(e, "one.txt"), "one\n")
        self.git(e, "add", "one.txt")
        self.assertCode(self.commit(e, "-m", "feat: first", "--", "one.txt"), 0)

        e = self.new_repo(empty=True)
        self.write(os.path.join(e, "one.txt"), "one\n")
        self.write(os.path.join(e, "extra.txt"), "extra\n")
        self.git(e, "add", "one.txt")
        self.add_hook(e, "git add extra.txt")
        self.assertCode(self.commit(e, "-m", "feat: first", "--", "one.txt"), 4)
        self.assertEqual(self.head(e), "none", "first commit undone")

    def test_subject_length(self) -> None:
        r = self.new_repo()
        self.add_hook(r, 'touch "$(git rev-parse --git-dir)/hook-ran"')
        self.write(os.path.join(r, "base.txt"), "long\n")
        self.git(r, "add", "base.txt")
        h, i = self.head(r), self.index_hash(r)
        subject = "feat(some-plan-slug): " + "x" * 51  # 73 chars
        res = self.commit(r, "-m", subject, "--", "base.txt")
        self.assertCode(res, 2)
        self.assertEqual((self.head(r), self.index_hash(r)), (h, i))
        self.assertFalse(os.path.exists(os.path.join(r, ".git", "hook-ran")), "no hook ran")
        self.assertIn("subject is 73 chars", res.err)
        self.assertNext(res, "fix the call")
        self.assertCode(self.commit(r, "-m", subject[:-1], "-m", f"{subject} in the body is fine", "--", "base.txt"), 0)

    def test_paths_must_be_repo_root_relative(self) -> None:
        r = self.new_repo()
        self.write(os.path.join(r, "dot.txt"), "dot\n")
        self.git(r, "add", "dot.txt")
        self.assertCode(self.commit(r, "-m", "feat: dot", "--", "./dot.txt"), 0)
        self.assertEqual(self.git(r, "show", "--name-only", "--format=", "HEAD"), "dot.txt")
        self.write(os.path.join(r, "dot.txt"), "dot2\n")
        self.git(r, "add", "dot.txt")
        h, i = self.head(r), self.index_hash(r)
        for bad in (os.path.join(r, "dot.txt"), "../dot.txt", "sub/../dot.txt", ".", "./"):
            self.assertCode(self.commit(r, "-m", "feat: dot", "--", bad), 2)
        self.assertEqual((self.head(r), self.index_hash(r)), (h, i))

    def test_usage_and_probes(self) -> None:
        r = self.new_repo()
        self.assertCode(self.commit(r, "--", "base.txt"), 2)
        self.assertCode(self.commit(r, "-m", "feat: x"), 2)
        self.assertCode(self.run_bs(self.mkdtemp(), "commit", "-m", "x", "--", "a"), 2)
        self.write(os.path.join(r, "ptest.txt"), "p\n")
        self.git(r, "add", "ptest.txt")
        self.write(os.path.join(r, ".probes", "x.sh"), "tmp\n")
        res = self.commit(r, "-m", "feat: ptest", "--", "ptest.txt")
        self.assertCode(res, 7)
        self.assertNext(res, "rm -rf .probes")

    def test_only(self) -> None:
        r = self.new_repo()
        self.write(os.path.join(r, "user.txt"), "user\n")
        self.write(os.path.join(r, "task.txt"), "task\n")
        self.git(r, "add", "user.txt", "task.txt")
        self.assertCode(self.commit(r, "--only", "-m", "feat: task", "--", "task.txt"), 0)
        self.assertEqual(self.git(r, "show", "--name-only", "--format=", "HEAD"), "task.txt")
        self.assertEqual(self.git(r, "diff", "--cached", "--name-only"), "user.txt", "user's staged change stays staged")

        self.write(os.path.join(r, "task.txt"), "task2\n")
        self.git(r, "add", "task.txt")
        # The hook "formats" task.txt in the commit's index only, so the working tree stays untouched.
        self.add_hook(r, 'blob=$(printf fixed | git hash-object -w --stdin) && git update-index --cacheinfo "100644,$blob,task.txt"')
        self.assertCode(self.commit(r, "--only", "-m", "feat: task", "--", "task.txt"), 0)
        self.assertEqual(self.git(r, "show", "HEAD:task.txt"), "fixed")
        self.assertEqual(self.git(r, "diff", "--cached", "--name-only", "--", "task.txt"), "")
        self.assertEqual(self.git(r, "diff", "--cached", "--name-only"), "user.txt")
        os.remove(os.path.join(r, ".git", "hooks", "pre-commit"))

        self.write(os.path.join(r, "sub", "f.txt"), "s\n")
        self.git(r, "add", "sub/f.txt")
        self.assertCode(self.commit(os.path.join(r, "sub"), "--only", "-m", "feat: sub", "--", "sub/f.txt"), 0)
        self.assertEqual(self.git(r, "show", "--name-only", "--format=", "HEAD"), "sub/f.txt")

        self.write(os.path.join(r, "docs", "a.md"), "d\n")
        h = self.head(r)
        self.assertCode(self.commit(r, "--only", "-m", "docs: a", "--", "docs/"), 2)
        res = self.commit(r, "--only", "-m", "docs: a", "--", "docs/a.md")
        self.assertCode(res, 2)
        self.assertIn("docs/a.md", res.err)
        self.assertCode(self.commit(r, "--only", "-m", "feat: nothing", "--", "sub/f.txt"), 6)
        self.assertEqual(self.head(r), h)
        self.assertEqual(self.git(r, "diff", "--cached", "--name-only"), "user.txt")

        self.write(os.path.join(r, "gone.txt"), "gone\n")
        self.git(r, "add", "gone.txt")
        self.git(r, "commit", "-q", "--only", "-m", "gone", "--", "gone.txt")
        self.git(r, "rm", "-q", "gone.txt")
        self.assertCode(self.commit(r, "--only", "-m", "chore: remove gone", "--", "gone.txt"), 0)
        self.assertEqual(self.git(r, "show", "--name-status", "--format=", "HEAD"), "D\tgone.txt")

    def test_only_on_unborn_head(self) -> None:
        e = self.new_repo(empty=True)
        self.write(os.path.join(e, "a.txt"), "a\n")
        self.write(os.path.join(e, "b.txt"), "b\n")
        self.git(e, "add", "a.txt", "b.txt")
        self.assertCode(self.commit(e, "--only", "-m", "feat: a", "--", "a.txt"), 0)
        self.assertEqual(self.git(e, "show", "--name-only", "--format=", "HEAD"), "a.txt")
        self.assertEqual(self.git(e, "diff", "--cached", "--name-only"), "b.txt")


class WorktreeTests(BsTestCase):
    def test_add_and_remove(self) -> None:
        r = self.new_repo()
        first = self.head(r)
        self.commit_file(r, "two.txt", "two\n", "two")
        res = self.run_bs(r, "worktree", "add", "HEAD~1", "base")
        self.assertCode(res, 0)
        wt = res.out
        self.assertEqual(self.head(wt), first)
        self.assertFalse(wt.startswith(r + os.sep), "worktree is outside the repo")
        self.assertEqual(os.path.basename(wt).split(".")[0], "bs-base")
        self.assertEqual(self.git(wt, "symbolic-ref", "-q", "HEAD", check=False), "", "detached HEAD")
        self.assertCode(self.run_bs(r, "worktree", "add", "no-such-ref"), 2)
        self.assertCode(self.run_bs(r, "worktree", "add", "HEAD", "../x"), 2)

        self.assertCode(self.run_bs(r, "worktree", "remove", r), 2)
        plain = self.mkdtemp("plain.")
        self.assertCode(self.run_bs(r, "worktree", "remove", plain), 2)
        self.assertTrue(os.path.isdir(plain))
        other = self.new_repo()
        other_wt = self.run_bs(other, "worktree", "add", "HEAD").out
        self.assertCode(self.run_bs(r, "worktree", "remove", other_wt), 2)
        self.assertTrue(os.path.isdir(other_wt), "refuses another repo's worktree")
        self.assertCode(self.run_bs(other, "worktree", "remove", other_wt), 0)

        self.assertCode(self.run_bs(r, "worktree", "remove", wt), 0)
        self.assertFalse(os.path.exists(wt))
        self.assertNotIn(wt, self.git(r, "worktree", "list", "--porcelain"))

    def test_add_failure_cleans_up(self) -> None:
        r = self.new_repo()
        tmp = self.mkdtemp("wt-tmp.")
        shutil.rmtree(os.path.join(r, ".git", "worktrees"), ignore_errors=True)
        self.write(os.path.join(r, ".git", "worktrees"), "")  # git cannot register the new worktree
        res = self.run_bs(r, "worktree", "add", "HEAD", env={"TMPDIR": tmp})
        self.assertCode(res, 3)
        self.assertTrue(res.err.strip(), "git's error is passed through")
        self.assertEqual(os.listdir(tmp), [], "temp directory removed")


class GateRunTests(BsTestCase):
    def test_gate_run(self) -> None:
        r = self.new_repo()
        env = {"TMPDIR": self.mkdtemp("gate-tmp.")}
        summary = re.compile(r"^exit=(\d+) secs=\d+ log=(.+)$")

        res = self.run_bs(r, "gate", "run", "--", "true", env=env)
        self.assertCode(res, 0)
        m = summary.match(res.out)
        self.assertTrue(m and m.group(1) == "0", res.out)
        self.assertEqual(res.err, "")
        self.assertRegex(self.read(m.group(2)), r"(?m)^exit=0 secs=\d+$")

        res = self.run_bs(r, "gate", "run", "--", "sh", "-c", "echo out-line; echo err-line >&2; exit 7", env=env)
        self.assertCode(res, 7)
        m = summary.match(res.out)
        self.assertTrue(m and m.group(1) == "7")
        self.assertIn("out-line", res.err)
        self.assertIn("err-line", res.err)
        log = self.read(m.group(2))
        self.assertIn("out-line", log)
        self.assertIn("err-line", log)
        self.assertRegex(log, r"(?m)^exit=7 secs=\d+$")

        res = self.run_bs(r, "gate", "run", "-c", "echo one && echo two", env=env)
        self.assertCode(res, 0)
        self.assertEqual(self.read(summary.match(res.out).group(2)).splitlines()[:2], ["one", "two"])
        res = self.run_bs(r, "gate", "run", "-c", "echo before && exit 4", env=env)
        self.assertCode(res, 4)
        self.assertIn("before", res.err)

        res = self.run_bs(r, "gate", "run", env=env)
        self.assertCode(res, 2)
        self.assertNext(res, "fix the call")
        self.assertCode(self.run_bs(r, "gate", "run", "-c", "", env=env), 2)

        os.mkdir(os.path.join(r, ".probes"))
        marker = os.path.join(r, "ran")
        res = self.run_bs(r, "gate", "run", "--", "touch", marker, env=env, check_tree=False)
        self.assertCode(res, 2)
        self.assertNext(res, "remove .probes/")
        self.assertFalse(os.path.exists(marker), "nothing run while .probes/ exists")


class VerifyCommitsTests(BsTestCase):
    def verify(self, repo: str, *args: str, branch: str = "feat/test-verify"):
        return self.run_bs(repo, "verify", "commits", "--branch", branch, "--base", "main", *args)

    def short(self, repo: str) -> str:
        return self.git(repo, "rev-parse", "--short", "HEAD")

    def test_verify(self) -> None:
        r = self.new_repo(branch="main")
        self.git(r, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git(r, "checkout", "-q", "-b", "feat/test-verify")
        self.commit_file(r, "app.js", "code\n", "feat: add app")
        c1 = self.short(r)
        full = f"Full gate: exit 0 @ {c1} (10s)"

        res = self.verify(r, "--role", "implementer", "--gate-line", full, branch="feat/other")
        self.assertCode(res, 4)
        self.assertNext(res, "branch mismatch")
        self.write(os.path.join(r, "dirty.txt"), "dirty\n")
        res = self.verify(r, "--role", "implementer", "--gate-line", full)
        self.assertCode(res, 5)
        self.assertNext(res, "Interrupted worker")
        os.remove(os.path.join(r, "dirty.txt"))

        res = self.verify(r, "--role", "implementer", "--gate-line", f"Full gate: exit 0 @ {c1} (289s) (format 1s, check 11s)")
        self.assertCode(res, 0)
        self.assertEqual(
            (res.field("GATE"), res.field("REASON"), res.field("FILES"), res.field("COMMIT_COUNT")),
            ("lint-and-tests", "full-gate-verified", "app.js", "1"),
        )
        for gate_line, extra, reason in (
            (full, ("--unconfirmed",), "unconfirmed"),
            ("Full gate: exit 0 @ 0000000 (10s)", (), "sha-mismatch"),
            (f"Docs gate: exit 0 @ {c1} (5s)", (), "docs-gate-not-fixer"),
            (f"Task gate: exit 0 @ {c1} (5s)", (), "task-gate-needs-plan"),
            ("Task gate: exit 0 @ 0000000 (5s)", ("--plan", "plans/demo-plan.md"), "sha-mismatch"),
        ):
            res = self.verify(r, "--role", "implementer", "--gate-line", gate_line, *extra)
            self.assertCode(res, 0)
            self.assertEqual((res.field("GATE"), res.field("REASON")), ("full-gate", reason), gate_line)

        res = self.verify(r, "--role", "implementer", "--plan", "plans/demo-plan.md", "--gate-line", f"Task gate: exit 0 @ {c1} (5s)")
        self.assertEqual(
            (res.code, res.field("GATE"), res.field("REASON")),
            (0, "lint-and-tests", "task-gate-verified"),
        )
        # mark-reviewed / mark-blocked persist review state and check branch/clean tree.
        mb = self.run_bs(r, "verify", "mark-blocked", "--branch", "feat/test-verify")
        self.assertEqual((mb.code, mb.field("BLOCKED")), (0, "BLOCKED_BY_DEFECTS"))
        self.assertCode(self.run_bs(r, "verify", "mark-blocked", "--branch", "feat/other"), 4)
        self.write(os.path.join(r, "dirty.txt"), "dirty\n")
        self.assertCode(self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/test-verify"), 5)
        # Explicit --head restores a review checkpoint on an already-committed ancestor even when dirty WIP sits on top.
        mr_dirty = self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/test-verify", "--head", "HEAD")
        self.assertEqual((mr_dirty.code, mr_dirty.field("HEAD"), mr_dirty.field("REVIEWED")), (0, self.short(r), "true"))
        self.assertCode(self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/other", "--head", "HEAD"), 4)
        self.assertCode(self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/test-verify", "--head", "no-such-ref"), 2)
        os.remove(os.path.join(r, "dirty.txt"))
        # Non-ancestor --head is rejected.
        self.git(r, "checkout", "-q", "-b", "feat/unrelated", "origin/main")
        self.commit_file(r, "other.js", "x\n", "feat: unrelated")
        unrelated_sha = self.head(r)
        self.git(r, "checkout", "-q", "feat/test-verify")
        self.assertCode(self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/test-verify", "--head", unrelated_sha), 2)
        self.git(r, "branch", "-D", "feat/unrelated")
        mr = self.run_bs(r, "verify", "mark-reviewed", "--branch", "feat/test-verify")
        self.assertEqual((mr.code, mr.field("REVIEWED")), (0, "true"))

        # Fixer commit touching only CHANGELOG.md and docs/.
        pre_fix = self.head(r)
        self.write(os.path.join(r, "CHANGELOG.md"), "entry\n")
        self.write(os.path.join(r, "docs", "guide.md"), "guide\n")
        self.git(r, "add", "CHANGELOG.md", "docs/guide.md")
        self.git(r, "commit", "-q", "-m", "fix: address review feedback")
        docs = f"Docs gate: exit 0 @ {self.short(r)} (12s)"
        res = self.verify(r, "--role", "fixer", "--since", pre_fix, "--gate-line", docs)
        self.assertEqual(
            (res.code, res.field("GATE"), res.field("REASON"), res.field("FILES")),
            (0, "lint-only", "docs-gate-verified", "CHANGELOG.md,docs/guide.md"),
        )
        res = self.verify(r, "--role", "fixer", "--gate-line", docs)
        self.assertEqual((res.field("GATE"), res.field("REASON")), ("full-gate", "docs-gate-needs-since"))

        # A fixer commit touching code cannot claim the Docs gate.
        pre_fix2 = self.head(r)
        self.write(os.path.join(r, "app.js"), "code\nmore\n")
        self.git(r, "add", "app.js")
        self.git(r, "commit", "-q", "-m", "fix: code change")
        c3 = self.short(r)
        res = self.verify(r, "--role", "fixer", "--since", pre_fix2, "--gate-line", f"Docs gate: exit 0 @ {c3} (5s)")
        self.assertEqual((res.field("GATE"), res.field("REASON")), ("full-gate", "docs-gate-touched-non-docs"))
        res = self.verify(r, "--role", "fixer", "--since", pre_fix2, "--gate-line", f"Full gate: exit 0 @ {c3} (100s)")
        self.assertEqual((res.field("GATE"), res.field("FILES")), ("lint-and-tests", "app.js"))

        # Harmless markdown list markers and bold/backtick wrappers on --gate-line.
        for fmt in (
            f"- Full gate: exit 0 @ {c3} (100s)",
            f"* Full gate: exit 0 @ {c3} (100s)",
            f"**Full gate: exit 0 @ {c3} (100s)**",
            f"- **Full gate: exit 0 @ {c3} (100s)**",
            f"**Full gate:** exit 0 @ {c3} (100s)",
            f"**Full gate**: exit 0 @ {c3} (100s)",
            f"- **Full gate:** `exit 0 @ {c3} (100s)`",
            f"* **`Full gate: exit 0 @ {c3} (100s)`**",
        ):
            res = self.verify(r, "--role", "fixer", "--since", pre_fix2, "--gate-line", fmt)
            self.assertEqual((res.field("GATE"), res.field("REASON")), ("lint-and-tests", "full-gate-verified"), fmt)
        for fmt, reason in (
            (f"- **Full gate:** exit 1 @ {c3} (100s)", "non-zero-or-incomplete"),
            ("- **Full gate:** exit 0 @ 0000000 (100s)", "sha-mismatch"),
            (f"**Note:** Full gate: exit 0 @ {c3} (100s)", "non-zero-or-incomplete"),
        ):
            res = self.verify(r, "--role", "fixer", "--since", pre_fix2, "--gate-line", fmt)
            self.assertEqual((res.field("GATE"), res.field("REASON")), ("full-gate", reason), fmt)

        pre_fix3 = self.head(r)
        self.write(os.path.join(r, "CHANGELOG.md"), "entry\nmore\n")
        self.git(r, "add", "CHANGELOG.md")
        self.git(r, "commit", "-q", "-m", "docs: update changelog")
        c4 = self.short(r)
        res = self.verify(r, "--role", "fixer", "--since", pre_fix3, "--gate-line", f"- **Docs gate:** exit 0 @ {c4} (5s)")
        self.assertEqual((res.field("GATE"), res.field("REASON")), ("lint-only", "docs-gate-verified"))

        # Leftover .probes/ hidden by .git/info/exclude still fails verify.
        self.write(os.path.join(r, ".git", "info", "exclude"), ".probes/\n")
        self.write(os.path.join(r, ".probes", "p.sh"), "probe\n")
        res = self.verify(r, "--role", "fixer", "--since", pre_fix3, "--gate-line", f"Docs gate: exit 0 @ {c4} (5s)")
        self.assertCode(res, 5)
        self.assertNext(res, "rm -rf .probes")
        shutil.rmtree(os.path.join(r, ".probes"))

        # A writer commit touching plans/follow-ups.md fails verify.
        pre_fix4 = self.head(r)
        self.commit_file(r, "plans/follow-ups.md", "- **Area:** stray\n", "docs: stray follow-up")
        res = self.verify(r, "--role", "fixer", "--since", pre_fix4, "--gate-line", f"Full gate: exit 0 @ {self.short(r)} (10s)")
        self.assertCode(res, 6)
        self.assertNext(res, "plans/follow-ups.md")

    def test_reused_branch_with_orchestrator_follow_ups(self) -> None:
        r = self.new_repo(branch="main")
        self.git(r, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git(r, "checkout", "-q", "-b", "feat/reused-branch")
        self.commit_file(r, "a.js", "one\n", "feat: first pass")
        self.commit_file(r, "plans/follow-ups.md", "- **Area:** recorded\n", "docs(reused): record review follow-ups")
        pre_imp = self.head(r)
        self.commit_file(r, "b.js", "two\n", "feat: second pass")
        gate = f"Full gate: exit 0 @ {self.short(r)} (10s)"
        self.assertCode(self.verify(r, "--role", "implementer", "--gate-line", gate, branch="feat/reused-branch"), 0)
        res = self.verify(r, "--role", "implementer", "--since", pre_imp, "--gate-line", gate, branch="feat/reused-branch")
        self.assertCode(res, 0)
        self.assertEqual(res.field("FILES"), "b.js")


class DiffTargetTests(BsTestCase):
    def target(self, cwd: str, *args: str):
        return self.run_bs(cwd, "diff", "target", *args)

    def test_local_targets(self) -> None:
        empty_tree = self.git(self.sandbox, "hash-object", "-t", "tree", "/dev/null")
        r = self.new_repo(branch="main")
        res = self.target(r)
        self.assertCode(res, 0)
        self.assertEqual(res.field("BASE", " "), empty_tree, "root commit: base is the empty tree")
        self.assertEqual(res.field("DIFF", " "), f"git diff {empty_tree} HEAD")
        self.assertEqual(res.field("NOTE", " "), "last-commit")
        self.assertEqual(res.field("WORKDIR", " "), os.path.realpath(r))
        self.assertEqual(res.field("UNTRACKED", " "), "none")

        self.commit_file(r, "two.txt", "two\n", "two")
        prev = self.git(r, "rev-parse", "HEAD~1")
        res = self.target(r)
        self.assertEqual((res.field("BASE", " "), res.field("DIFF", " ")), (prev, f"git diff {prev} HEAD"), "clean main: last commit")
        self.write(os.path.join(r, "two.txt"), "two\nedit\n")
        res = self.target(r)
        head = self.head(r)
        self.assertEqual((res.field("BASE", " "), res.field("DIFF", " "), res.field("NOTE", " ")), (head, f"git diff {head}", ""))
        self.git(r, "checkout", "-q", "--", "two.txt")

        for rel in ("sp ace.txt", "café.txt", "sub/n.txt"):
            self.write(os.path.join(r, rel), "u\n")
        res = self.target(r)
        self.assertEqual(res.field("NOTE", " "), "", "untracked only: not the last-commit fallback")
        self.assertEqual(res.fields("UNTRACKED", " "), ["café.txt", "sp ace.txt", "sub/n.txt"])
        self.assertEqual(self.target(os.path.join(r, "sub")).out, res.out, "same output from a subdirectory")
        for rel in ("sp ace.txt", "café.txt"):
            os.remove(os.path.join(r, rel))
        shutil.rmtree(os.path.join(r, "sub"))

        self.git(r, "checkout", "-q", "-b", "feat/x")
        self.commit_file(r, "f.txt", "f\n", "f")
        main_sha = self.git(r, "rev-parse", "main")
        res = self.target(r)
        self.assertEqual((res.field("BASE", " "), res.field("DIFF", " ")), (main_sha, f"git diff {main_sha}"))
        older = self.git(r, "rev-parse", "main~1")
        self.git(r, "update-ref", "refs/remotes/origin/main", older)
        self.assertEqual(self.target(r).field("BASE", " "), older, "origin/main preferred over main")
        self.git(r, "branch", "-q", "trunk", "main~1")
        self.git(r, "update-ref", "refs/remotes/origin/trunk", older)
        self.git(r, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self.git(r, "checkout", "-q", "main")
        self.assertEqual(self.target(r).field("BASE", " "), older, "origin/HEAD names the default branch")
        self.git(r, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.git(r, "remote", "add", "origin", os.path.join(self.sandbox, "unused-origin.git"))
        self.git(r, "config", "branch.main.remote", "origin")
        self.git(r, "config", "branch.main.merge", "refs/heads/main")
        self.write(os.path.join(r, "two.txt"), "two\nup\n")
        self.assertEqual(self.target(r).field("BASE", " "), older, "default branch with upstream: merge-base with it")
        self.git(r, "checkout", "-q", "--", "two.txt")

        res = self.target(r, "feat/x")
        self.assertEqual(
            (res.field("BASE", " "), res.field("DIFF", " "), res.field("UNTRACKED", " ")),
            ("feat/x", "git diff feat/x...HEAD", "none"),
        )
        res = self.target(r, "main~1...feat/x")
        self.assertEqual((res.field("BASE", " "), res.field("DIFF", " ")), ("main~1", "git diff main~1...feat/x"))
        self.assertCode(self.target(r, "no-such-branch"), 2)

        # A linked worktree (e.g. a T3 Code thread) whose local main is stale: reviewing against the
        # remote base shows only the task's change; the stale local main would add the upstream commit too.
        up_blob = self.git_input(r, "up\n", "hash-object", "-w", "--stdin")
        up_tree = self.git_input(r, self.git(r, "ls-tree", "main") + f"\n100644 blob {up_blob}\tupstream.txt\n", "mktree")
        up_sha = self.git(r, "commit-tree", "-p", "main", "-m", "upstream", up_tree)
        self.git(r, "update-ref", "refs/remotes/origin/main", up_sha)
        wt = os.path.join(self.sandbox, "thread-wt")
        self.git(r, "worktree", "add", "-q", "--no-track", "-b", "fix/wt", wt, "origin/main")
        self.commit_file(wt, "task.txt", "t\n", "task")
        res = self.target(wt, "origin/main")
        self.assertCode(res, 0)
        self.assertEqual((res.field("BASE", " "), res.field("WORKDIR", " ")), ("origin/main", os.path.realpath(wt)))
        self.assertEqual(self.git(wt, *res.field("DIFF", " ").split()[1:], "--name-only"), "task.txt")
        self.assertIn("upstream.txt", self.git(wt, "diff", "--name-only", "main...HEAD").splitlines())

    def test_unborn_and_outside(self) -> None:
        self.assertCode(self.target(self.new_repo(empty=True)), 2)
        self.assertCode(self.target(self.mkdtemp()), 2)

    def test_pull_request_target(self) -> None:
        origin = os.path.join(self.sandbox, "origin.git")
        self.git(self.sandbox, "init", "-q", "--bare", origin)
        r = self.new_repo(branch="main")
        self.git(r, "remote", "add", "origin", origin)
        self.git(r, "push", "-q", "origin", "main")
        self.git(r, "checkout", "-q", "-b", "pr-head")
        pr_sha = self.commit_file(r, "pr.txt", "pr\n", "pr")
        self.git(r, "push", "-q", "origin", "HEAD:refs/pull/7/head")
        self.git(r, "checkout", "-q", "main")
        self.git(r, "branch", "-q", "-D", "pr-head")

        self.gh_json("pr-view.json", {"baseRefName": "main", "headRefOid": pr_sha})
        res = self.target(r, "#7")
        self.assertCode(res, 0)
        wt = res.field("WORKDIR", " ")
        self.assertEqual(
            (res.field("BASE", " "), res.field("DIFF", " "), res.field("PR", " ")),
            ("origin/main", "git diff origin/main...HEAD", "7"),
        )
        self.assertEqual(self.head(wt), pr_sha)
        self.assertFalse(wt.startswith(r + os.sep))
        self.assertTrue(self.git(r, "rev-parse", "-q", "--verify", "refs/bs-review/pr-7"))
        self.assertEqual(self.gh_calls("pr view 7 --json baseRefName,headRefOid"), 1)

        self.assertCode(self.run_bs(r, "diff", "cleanup", r, "7"), 2)
        self.assertTrue(os.path.isdir(wt), "cleanup refuses the main checkout")
        self.assertCode(self.run_bs(r, "diff", "cleanup", wt, "7"), 0)
        self.assertFalse(os.path.exists(wt))
        self.assertNotIn(wt, self.git(r, "worktree", "list", "--porcelain"))
        self.assertEqual(self.git(r, "rev-parse", "-q", "--verify", "refs/bs-review/pr-7", check=False), "")

        res = self.target(r, "https://github.com/o/r/pull/7/files")
        self.assertEqual(res.field("PR", " "), "7")
        self.run_bs(r, "diff", "cleanup", res.field("WORKDIR", " "), "7")

    def test_malformed_gh_output(self) -> None:
        r = self.new_repo(branch="main")
        self.gh_file("pr-view.json", "not json\n")
        res = self.target(r, "#7")
        self.assertCode(res, 3)
        self.assertIn("unexpected gh output", res.err)


if __name__ == "__main__":
    unittest.main()
