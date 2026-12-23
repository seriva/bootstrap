"""bs plan state / branch / drift against throwaway repos."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import BsTestCase  # noqa: E402

TASKS_OPEN = """## Implementation Tasks

```markdown
- [ ] Task 9.9: example inside a fence
```

### Phase 1: Core
- [x] Task 1.1: done
  - Files: `a`
- [x] Task 1.2: done

### Phase 2: More
- [x] Task 2.1: done
- [ ] Task 2.2: pending

### Phase 3: Last
- [ ] Task 3.1: pending

## Notes
- [ ] Task 8.1: not a task, after the section"""

TASKS_DONE = """## Implementation Tasks

- [x] Task 1: done
- [X] Task 2: done"""

TASKS_FLAT = """## Implementation Tasks

- [x] Task 1: first
- [ ] Task 2: second
  - Files: `b`"""

TASKS_NO_COLON = """## Implementation Tasks

- [ ] Task 1 — build core
- [ ] Task 2 (polish)"""


class PlanStateTests(BsTestCase):
    def write_plan(self, path: str, status: str, body: str) -> None:
        self.write(path, f"# Plan\n\n**Version:** continuous  \n{status}\n\n---\n\n{body}\n")

    def test_plan_state(self) -> None:
        r = self.new_repo()
        res = self.run_bs(r, "plan", "state", "active")
        self.assertEqual((res.code, res.out), (0, ""), "no plans/ dir")
        plans = os.path.join(r, "plans")
        self.write_plan(f"{plans}/a-plan.md", "**Status:** In Progress  ", TASKS_OPEN)
        self.write_plan(f"{plans}/v1.0.0/b-plan.md", "**Status:** Draft", TASKS_DONE)
        self.write_plan(f"{plans}/v3.0.0/01-prep/nested-plan.md", "**Status:** Draft", TASKS_OPEN)
        self.write_plan(f"{plans}/c-plan.md", "**Status:** Completed (2026-01-01)", TASKS_OPEN)
        self.write_plan(f"{plans}/archive/d-plan.md", "**Status:** In Progress", TASKS_OPEN)
        for name in ("template.md", "follow-ups.md", "roadmap.md"):
            self.write_plan(f"{plans}/{name}", "**Status:** Draft", TASKS_OPEN if name == "template.md" else "")
        self.write_plan(f"{plans}/e-plan.md", "**Status:** Draft", "No tasks yet.")
        self.write_plan(f"{plans}/flat-plan.md", "**Status:** In Progress", TASKS_FLAT)
        self.write_plan(f"{plans}/nocolon-plan.md", "**Status:** Draft", TASKS_NO_COLON)
        os.makedirs(os.path.join(r, "sub"))

        active = "plans/a-plan.md\nplans/e-plan.md\nplans/flat-plan.md\nplans/nocolon-plan.md\nplans/v1.0.0/b-plan.md\nplans/v3.0.0/01-prep/nested-plan.md"
        self.assertEqual(self.run_bs(r, "plan", "state", "active").out, active)
        self.assertEqual(self.run_bs(os.path.join(r, "sub"), "plan", "state", "active").out, active, "from a subdirectory")
        for cwd in (r, os.path.join(r, "sub")):
            self.assertEqual(self.run_bs(cwd, "plan", "state", "plans/a-plan.md").out, "open 2.2 3/5")
        self.assertEqual(self.run_bs(r, "plan", "state", "plans/flat-plan.md").out, "open 2 1/2")
        self.assertEqual(self.run_bs(r, "plan", "state", "plans/nocolon-plan.md").out, "open 1 0/2")
        for plan, want in (
            ("plans/v1.0.0/b-plan.md", "finishing 2/2"),
            ("plans/c-plan.md", "closed"),
            ("plans/archive/d-plan.md", "closed"),
        ):
            self.assertEqual(self.run_bs(r, "plan", "state", plan).out, want, plan)
        self.write(f"{plans}/f-plan.md", "# Plan\n\n- [ ] Task 1.1: x\n")
        for args in (("plans/e-plan.md",), ("plans/missing-plan.md",), ("plans/f-plan.md",), ()):
            self.assertCode(self.run_bs(r, "plan", "state", *args), 2)


class PlanBranchTests(BsTestCase):
    def setUp(self) -> None:
        super().setUp()
        # Origin with main, a release branch, and committed plans; the clone is what bs runs in.
        self.origin = os.path.join(self.sandbox, "plan-origin.git")
        self.git(self.sandbox, "init", "-q", "--bare", self.origin)
        r = self.r = self.new_repo(branch="main")
        self.git(r, "remote", "add", "origin", self.origin)
        self.write(f"{r}/plans/demo-plan.md", "# Demo\n\n**Status:** Draft  \n**Version:** continuous  \n\nBody line.  \n")
        self.write(f"{r}/plans/tick-plan.md", "# Tick\n\n**Status:** In Progress  \n**Base branch:** `main`  \n\nBody.\n")
        self.write(f"{r}/plans/nostatus-plan.md", "# None\n\nNo status here.\n")
        self.git(r, "add", "plans")
        self.git(r, "commit", "-q", "-m", "plans")
        self.git(r, "push", "-q", "-u", "origin", "main")
        self.git(r, "remote", "set-head", "origin", "main")
        self.git(r, "checkout", "-q", "-b", "release/1.x")
        self.commit_file(r, "plans/rel-plan.md", "# Rel\n\n**Status:** Draft\n**Base branch:** `gone`  \n**Base branch:** stale  \n", "rel")
        self.git(r, "push", "-q", "-u", "origin", "release/1.x")
        self.git(r, "checkout", "-q", "main")

    def branch(self, plan: str):
        return self.run_bs(self.r, "plan", "branch", plan, check_tree=False)

    def current(self) -> str:
        return self.git(self.r, "symbolic-ref", "--short", "HEAD")

    def has_branch(self, name: str) -> bool:
        return bool(self.git(self.r, "show-ref", "--verify", f"refs/heads/{name}", check=False))

    def test_new_plan_and_rerun(self) -> None:
        r = self.r
        res = self.branch("plans/demo-plan.md")
        self.assertCode(res, 0)
        self.assertEqual(
            (res.field("PLAN_BRANCH"), res.field("BASE_BRANCH"), res.field("CREATED")), ("feat/demo", "main", "true")
        )
        self.assertEqual(self.current(), "feat/demo")
        self.assertEqual(
            self.read(f"{r}/plans/demo-plan.md"),
            "# Demo\n\n**Status:** In Progress  \n**Base branch:** main  \n**Version:** continuous  \n\nBody line.  \n",
            "header rewritten, body untouched",
        )
        self.assertEqual(self.git(r, "log", "-1", "--format=%s"), "docs(demo): start plan")
        self.assertEqual(res.field("COMMITTED"), self.git(r, "rev-parse", "--short", "HEAD"))
        self.assertEqual(self.git(r, "rev-parse", "origin/feat/demo"), self.head(r), "pushed with tracking")
        self.assertEqual(self.git(r, "status", "--porcelain"), "")

        head = self.head(r)
        res = self.branch("plans/demo-plan.md")
        self.assertEqual((res.field("COMMITTED"), res.field("CREATED"), self.head(r)), ("none", "false", head), "rerun is a no-op")

        self.git(r, "checkout", "-q", "-b", "fix/other", "main")
        res = self.branch("plans/demo-plan.md")
        self.assertEqual(self.current(), "feat/demo")
        self.assertEqual((res.field("BASE_BRANCH"), res.field("START_BRANCH")), ("main", "fix/other"), "recorded base wins")

        self.write(f"{r}/junk.txt", "junk\n")
        res = self.branch("plans/demo-plan.md")
        self.assertCode(res, 4)
        self.assertIn("junk.txt", res.err)
        self.assertNext(res, "ask the user to commit or clean")
        self.assertEqual(self.head(r), head)
        os.remove(f"{r}/junk.txt")

        self.git(r, "checkout", "-q", "main")
        wt = os.path.join(self.sandbox, "demo-wt")
        self.git(r, "worktree", "add", "-q", wt, "feat/demo")
        res = self.branch("plans/demo-plan.md")
        self.assertCode(res, 2)
        self.assertNext(res, "continue in that worktree or free the branch")
        self.git(r, "worktree", "remove", wt)

        res = self.branch(f"{r}/plans/demo-plan.md")
        self.assertEqual((res.code, res.field("PLAN_BRANCH")), (0, "feat/demo"), "absolute path inside the repo")

    def test_base_lines(self) -> None:
        r = self.r
        self.git(r, "checkout", "-q", "release/1.x")
        res = self.branch("plans/rel-plan.md")
        self.assertEqual(res.field("BASE_BRANCH"), "release/1.x")
        rel = self.read(f"{r}/plans/rel-plan.md").splitlines()
        self.assertEqual([ln for ln in rel if ln.startswith("**Base branch:**")], ["**Base branch:** release/1.x  "])
        self.assertIn("**Status:** In Progress  ", rel, "Draft without trailing spaces flips too")

        self.git(r, "checkout", "-q", "main")
        res = self.branch("plans/tick-plan.md")
        self.assertEqual(res.field("COMMITTED"), "none")
        self.assertIn("**Base branch:** `main`  ", self.read(f"{r}/plans/tick-plan.md").splitlines())

    def test_refusals(self) -> None:
        r = self.r
        self.git(r, "checkout", "-q", "-b", "topic/side", "main")
        self.commit_file(r, "plans/side-plan.md", "# Side\n\n**Status:** Draft\n", "side")
        self.assertCode(self.branch("plans/side-plan.md"), 2)
        self.assertFalse(self.has_branch("feat/side"), "plan only on a feature branch: no branch")
        self.assertEqual(self.current(), "topic/side")
        self.assertCode(self.branch("plans/nostatus-plan.md"), 2)
        self.assertFalse(self.has_branch("feat/nostatus"))
        self.assertCode(self.branch("plans/missing-plan.md"), 2)
        outside = self.write(os.path.join(self.sandbox, "outside-plan.md"), "# Outside\n\n**Status:** Draft\n")
        self.assertCode(self.branch(outside), 2)
        self.assertFalse(self.has_branch("feat/outside"))

    def test_local_only_branch_gets_pushed(self) -> None:
        r = self.r
        self.git(r, "checkout", "-q", "-b", "feat/localonly")
        self.commit_file(r, "plans/localonly-plan.md", "# LocalOnly\n\n**Status:** In Progress  \n**Base branch:** main  \n", "localonly")
        self.assertCode(self.branch("plans/localonly-plan.md"), 0)
        self.assertEqual(self.git(r, "rev-parse", "@{upstream}"), self.head(r))

    def test_stale_local_main(self) -> None:
        r = self.r
        other = os.path.join(self.sandbox, "plan-other")
        self.git(self.sandbox, "clone", "-q", "-b", "main", self.origin, other)
        fresh = self.commit_file(other, "plans/fresh-plan.md", "# Fresh\n\n**Status:** Draft\n", "add fresh plan")
        self.git(other, "push", "-q", "origin", "main")
        self.git(r, "checkout", "-q", "-b", "topic/unrelated")
        self.git(r, "fetch", "-q", "origin")
        self.commit_file(r, "plans/fresh-plan.md", self.read(f"{other}/plans/fresh-plan.md"), "copy fresh")
        self.assertCode(self.branch("plans/fresh-plan.md"), 0)
        self.assertEqual(self.git(r, "rev-parse", "HEAD~1"), fresh, "branched from origin/main")

    def test_failing_hook_rolls_back(self) -> None:
        r = self.r
        self.commit_file(r, "plans/hook-plan.md", "# Hook\n\n**Status:** Draft\n", "add hook plan")
        self.git(r, "push", "-q", "origin", "main")
        self.add_hook(r, 'echo "biome: not found" >&2; exit 1')
        res = self.branch("plans/hook-plan.md")
        self.assertCode(res, 5)
        self.assertIn("biome: not found", res.err)
        self.assertNext(res, "install the project's locked dependencies")
        self.assertEqual(sum(ln.startswith("next: ") for ln in res.err.splitlines()), 1, "bs commit's own next line not passed through")
        self.assertEqual(self.git(r, "status", "--porcelain"), "", "header edit rolled back")
        os.remove(f"{r}/.git/hooks/pre-commit")
        self.assertCode(self.branch("plans/hook-plan.md"), 0)
        self.assertEqual(self.git(r, "log", "-1", "--format=%s"), "docs(hook): start plan")

    def test_failed_push_is_retried(self) -> None:
        r = self.r
        self.commit_file(r, "plans/push-plan.md", "# Push\n\n**Status:** Draft\n", "add push plan")
        self.git(r, "push", "-q", "origin", "main")
        self.git(r, "push", "-q", "origin", "main:feat/push")
        self.git(r, "branch", "-q", "--track", "feat/push", "origin/feat/push")
        self.git(r, "remote", "set-url", "--push", "origin", os.path.join(self.sandbox, "no-such-origin.git"))
        res = self.branch("plans/push-plan.md")
        self.assertCode(res, 3)
        self.assertNext(res, "re-run once")
        self.git(r, "remote", "set-url", "--push", "origin", self.origin)
        res = self.branch("plans/push-plan.md")
        self.assertEqual((res.code, res.field("COMMITTED")), (0, "none"))
        self.assertEqual(self.git(r, "rev-parse", "origin/feat/push"), self.git(r, "rev-parse", "feat/push"))

    def test_deleted_remote_upstream_is_recreated(self) -> None:
        r = self.r
        self.commit_file(r, "plans/gone-plan.md", "# Gone\n\n**Status:** Draft\n", "add gone plan")
        self.git(r, "push", "-q", "origin", "main")
        self.git(r, "push", "-q", "origin", "main:feat/gone")
        self.git(r, "fetch", "-q", "origin")
        self.git(r, "checkout", "-q", "-b", "feat/gone", "--track", "origin/feat/gone")
        # Delete the remote branch directly on origin, leaving a stale local remote-tracking ref.
        self.git(self.origin, "update-ref", "-d", "refs/heads/feat/gone")
        res = self.branch("plans/gone-plan.md")
        self.assertCode(res, 0)
        self.assertEqual(self.current(), "feat/gone")
        self.assertEqual(self.git(r, "rev-parse", "origin/feat/gone"), self.head(r))
        self.assertIn("**Status:** In Progress", self.read(f"{r}/plans/gone-plan.md"))

    def test_pull_failure_includes_git_stderr(self) -> None:
        r = self.r
        self.commit_file(r, "plans/div-plan.md", "# Div\n\n**Status:** Draft\n", "add div plan")
        self.git(r, "push", "-q", "origin", "main")
        self.assertCode(self.branch("plans/div-plan.md"), 0)
        other = os.path.join(self.sandbox, "div-other")
        self.git(self.sandbox, "clone", "-q", "-b", "feat/div", self.origin, other)
        self.commit_file(other, "remote.txt", "remote\n", "remote commit")
        self.git(other, "push", "-q", "origin", "feat/div")
        self.commit_file(r, "local.txt", "local\n", "local commit")
        res = self.branch("plans/div-plan.md")
        self.assertCode(res, 3)
        self.assertIn("bs plan branch: git pull on feat/div failed", res.err)
        self.assertIn("fast-forward", res.err.lower())


class PlanDriftTests(BsTestCase):
    def test_drift(self) -> None:
        r = self.new_repo(branch="main")
        self.write(
            f"{r}/plans/roadmap.md",
            """# Roadmap

| Area | Difficulty | Status | Notes |
|---|---|---|---|
| [Alpha](v1.0.0/alpha-plan.md) | Medium | Completed (2026-11-10) | Older completed plan |
| [Beta](v1.0.0/beta-plan.md) | Medium | Completed (2026-11-20) | Newer completed plan |
| Gamma | High | Completed (2026-11-22) | Mentions [other-plan.md](v1.0.0/other-plan.md) in notes. See [gamma-plan.md](v1.0.0/gamma-plan.md). |
| [Beta Extra](v1.0.0/beta-extra-plan.md) | Low | Completed (2026-11-24) | Substring guard |
| [Target](v1.0.0/target-plan.md) | Medium | Completed (2026-11-25) | Own plan guard |
| [Delta](archive/delta-plan.md) | Low | Completed (2026-11-21) | Archived continuous plan |
""",
        )
        tasks = "## Implementation Tasks\n### Phase 1: One\n- [ ] Task 1.1\n"
        self.write(
            f"{r}/plans/v1.0.0/target-plan.md",
            "# Target\n**Status:** Draft\n**Related:** Follows `alpha`, `beta`, `gamma`, `other`, `delta-plan.md`, and `target`.\n" + tasks,
        )
        self.write(f"{r}/plans/v1.0.0/none-plan.md", "# None\n**Status:** Draft\n**Related:** None\n" + tasks)
        self.git(r, "add", "plans")
        date = {"GIT_AUTHOR_DATE": "2026-11-15T12:00:00Z", "GIT_COMMITTER_DATE": "2026-11-15T12:00:00Z"}
        self.git(r, "commit", "-q", "-m", "docs: add plans and roadmap", env=date)
        self.git(r, "update-ref", "refs/remotes/origin/main", "HEAD")

        res = self.run_bs(r, "plan", "drift", "plans/v1.0.0/target-plan.md", "main")
        self.assertCode(res, 0)
        self.assertEqual(res.out, "beta 2026-11-20\ndelta 2026-11-21\ngamma 2026-11-22", "only newer related plans")
        self.assertEqual(self.run_bs(r, "plan", "drift", "plans/v1.0.0/none-plan.md", "main").out, "")
        self.write(f"{r}/plans/v1.0.0/uncommitted-plan.md", "# Uncommitted\n**Status:** Draft\n**Related:** `beta`\n" + tasks)
        res = self.run_bs(r, "plan", "drift", "plans/v1.0.0/uncommitted-plan.md", "main")
        self.assertEqual((res.code, res.out), (0, ""), "plan not yet on base")
        os.remove(f"{r}/plans/v1.0.0/uncommitted-plan.md")
        self.assertCode(self.run_bs(r, "plan", "drift", "plans/v1.0.0/target-plan.md", "no-such-branch"), 2)


if __name__ == "__main__":
    unittest.main()
