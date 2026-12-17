"""bs init and bs sync against throwaway directories."""

from __future__ import annotations

import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import REPO_DIR, BsTestCase, tree_hash  # noqa: E402

SCAFFOLD = os.path.join(REPO_DIR, "scaffold")
INIT_FILES = (
    "AGENTS.md", "CLAUDE.md", "lefthook.yml", "lefthook-bootstrap.yml", ".gitignore", ".github/dependabot.yml",
    ".github/workflows/ci.yml", "plans/template.md", "plans/follow-ups.md",
    "plans/roadmap.md", "CHANGELOG.md",
)


class InitTests(BsTestCase):
    def init(self, *args: str):
        return self.run_bs(self.sandbox, "init", *args, check_tree=False)

    def test_profiles(self) -> None:
        for profile, model in (("continuous", "Continuous"), ("versioned", "Semantic Versioning")):
            with self.subTest(profile):
                target = os.path.join(self.sandbox, f"init-{profile}")
                self.assertCode(self.init(target, "--type", profile), 0)
                for rel in INIT_FILES:
                    self.assertTrue(os.path.isfile(os.path.join(target, rel)), rel)
                self.assertTrue(os.path.isdir(os.path.join(target, ".git")))
                self.assertIn(f"- **Release Model**: {model}\n", self.read(os.path.join(target, "AGENTS.md")))
                self.assertEqual(
                    self.read(os.path.join(target, "CHANGELOG.md")),
                    self.read(os.path.join(SCAFFOLD, "templates", profile, "CHANGELOG.md")),
                )
                self.assertEqual(os.path.isfile(os.path.join(target, "plans", "archive", ".gitkeep")), profile == "continuous")
                res = self.init(target, "--type", profile)
                self.assertCode(res, 2)
                self.assertNext(res, "--force")
                self.assertCode(self.init(target, f"--type={profile}", "--force"), 0)

    def test_scaffold_ci_has_no_phase_skip(self) -> None:
        ci = self.read(os.path.join(SCAFFOLD, ".github", "workflows", "ci.yml"))
        self.assertNotIn("-phase-", ci)
        self.assertNotIn("\n  workflow_dispatch:", ci)
        self.assertNotIn(") →", self.read(os.path.join(SCAFFOLD, "plans", "follow-ups.md")))

    def test_usage(self) -> None:
        self.assertCode(self.init(os.path.join(self.sandbox, "bad"), "--type", "nightly"), 2)
        self.assertFalse(os.path.exists(os.path.join(self.sandbox, "bad")))
        self.assertCode(self.init(), 2)
        self.assertCode(self.init("a", "b"), 2)

    def test_json(self) -> None:
        res = self.run_bs(self.sandbox, "--json", "init", os.path.join(self.sandbox, "j"), check_tree=False)
        data = json.loads(res.out)
        self.assertEqual((data["profile"], data["git_init"], len(data["files"])), ("continuous", True, len(INIT_FILES)))


class SyncTests(BsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.target = os.path.join(self.sandbox, "proj")
        self.assertCode(self.run_bs(self.sandbox, "init", self.target, check_tree=False), 0)

    def sync(self, *args: str):
        return self.run_bs(self.sandbox, "sync", *args, check_tree=False)

    def test_drift_repair_and_idempotency(self) -> None:
        t = self.target
        self.assertCode(self.sync("--check", t), 0)
        agents = os.path.join(t, "AGENTS.md")
        text = self.read(agents)
        self.write(agents, text.replace("## 2. Git Standards", "- drifted rule\n\n## 2. Git Standards", 1))
        os.remove(os.path.join(t, "CLAUDE.md"))
        for rel in ("plans/template.md", "lefthook-bootstrap.yml"):
            with open(os.path.join(t, rel), "a", encoding="utf-8") as f:
                f.write("# drift\n")
        part2 = text[text.index("# Part 2") :]

        res = self.sync("--check", t)
        self.assertCode(res, 1)
        self.assertNext(res, "bs sync")
        self.assertIn("drift found", res.err)
        self.assertIn("[WOULD UPDATE]", res.out)
        before = tree_hash(t)
        self.assertCode(self.sync("--dry-run", t), 0)
        self.assertEqual(tree_hash(t), before, "--dry-run writes nothing")
        self.assertCode(self.sync(t), 0)
        self.assertCode(self.sync("--check", t), 0)
        self.assertEqual(self.read(os.path.join(t, "CLAUDE.md")), self.read(os.path.join(SCAFFOLD, "CLAUDE.md")))
        self.assertTrue(self.read(agents).endswith(part2), "Part 2 kept")
        self.assertNotIn("drifted rule", self.read(agents))
        before = tree_hash(t)
        self.assertCode(self.sync(t), 0)
        self.assertEqual(tree_hash(t), before, "second sync is a no-op")

    def test_lefthook_is_reported_not_rewritten(self) -> None:
        path = os.path.join(self.target, "lefthook.yml")
        self.write(path, self.read(path).replace("lefthook-bootstrap.yml", "other.yml"))
        self.assertCode(self.sync("--check", self.target), 1)
        self.sync(self.target)
        self.assertIn("other.yml", self.read(path))

    def test_gitignore_block(self) -> None:
        path = os.path.join(self.target, ".gitignore")
        self.write(path, self.read(path).rstrip("\n"))
        self.assertCode(self.sync(self.target), 0)
        self.assertEqual(self.read(path).count("# >>> bootstrap-managed\n"), 1, "block at EOF without a newline is replaced in place")
        self.write(path, "my-local-dir/\n")
        self.assertCode(self.sync(self.target), 0)
        text = self.read(path)
        self.assertTrue(text.startswith("my-local-dir/\n"), "own lines kept")
        self.assertEqual(text.count("# >>> bootstrap-managed\n"), 1, "block appended once")
        self.assertCode(self.sync("--check", self.target), 0)

    def test_repo_without_part1_is_left_alone(self) -> None:
        foreign = os.path.join(self.sandbox, "foreign")
        self.write(os.path.join(foreign, "AGENTS.md"), "# Agents\nOwn notes.\n")
        self.write(os.path.join(foreign, "CLAUDE.md"), "Own Claude notes.\n")
        before = tree_hash(foreign)
        self.assertCode(self.sync("--check", foreign), 1)
        self.sync(foreign)
        self.assertEqual(tree_hash(foreign), before)
        empty = self.mkdtemp("no-agents.")
        self.assertCode(self.sync("--check", empty), 1)
        self.assertEqual(os.listdir(empty), [])

    def test_default_targets_follow_the_current_directory(self) -> None:
        self.assertCode(self.sync("--check", os.path.join(self.target, "AGENTS.md")), 0)
        dev = self.mkdtemp("dev.")
        shutil.copytree(self.target, os.path.join(dev, "app"))
        os.makedirs(os.path.join(dev, "not-bootstrapped"))
        # A bootstrap checkout is recognized by its layout: only its AGENTS.md Part 1 is synced, never scaffold/ itself.
        boot = os.path.join(dev, "bootstrap")
        shutil.copytree(SCAFFOLD, os.path.join(boot, "scaffold"))
        os.makedirs(os.path.join(boot, "workflows", "cli", "bs_cli"))
        shutil.copyfile(os.path.join(REPO_DIR, "AGENTS.md"), os.path.join(boot, "AGENTS.md"))

        def names(cwd: str) -> dict[str, list[str]]:
            res = self.run_bs(cwd, "--json", "sync", "--check", check_tree=False)
            self.assertCode(res, 0)
            return {t["name"]: [i["label"] for i in t["items"]] for t in json.loads(res.out)["targets"]}

        from_dev = names(dev)
        self.assertEqual(sorted(from_dev), ["app", "bootstrap"], "direct subdirectories with an AGENTS.md")
        self.assertEqual(from_dev["bootstrap"], ["AGENTS.md Part 1"])
        self.assertEqual(sorted(names(os.path.join(dev, "app"))), ["app"], "inside a repo: just that repo")
        self.assertEqual(sorted(names(boot)), ["bootstrap"], "inside the bootstrap repo: scaffold/ is not a target")
        self.assertEqual(names(os.path.join(dev, "not-bootstrapped")), {})

    def test_bootstrap_repo_agents_md_matches_scaffold(self) -> None:
        res = self.run_bs(REPO_DIR, "sync", "--check", REPO_DIR, check_tree=False)
        self.assertCode(res, 0)

    def test_usage(self) -> None:
        self.assertCode(self.sync("--bogus"), 2)
        self.assertCode(self.sync(os.path.join(self.sandbox, "missing")), 2)


if __name__ == "__main__":
    unittest.main()
