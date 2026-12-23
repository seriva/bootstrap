"""install.sh / bs install into a sandboxed $HOME, and the integrity of what agents read (docs, skills, flows)."""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, TESTS_DIR)
from support import BS, CLI_DIR, REPO_DIR, BsTestCase  # noqa: E402

sys.path.insert(0, CLI_DIR)
from bs_cli import review_state  # noqa: E402
from bs_cli.main import _DISPATCH  # noqa: E402

WORKFLOWS = os.path.join(REPO_DIR, "workflows")
SKILLS = sorted(os.listdir(os.path.join(WORKFLOWS, "skills")))
# Raise only on purpose; prefer moving a mechanical rule into a bs helper and its tests.
DOC_WORD_BUDGET = 11000  # everything agents read; lower it as docs shrink, never raise it to fit


def md_names(directory: str) -> set[str]:
    return {n for n in os.listdir(directory) if n.endswith(".md")}


def tree_files(root: str) -> set[str]:
    return {os.path.relpath(os.path.join(d, f), root) for d, _, files in os.walk(root) for f in files}


class InstallTests(BsTestCase):
    shared_home = ""

    def setUp(self) -> None:
        super().setUp()
        # One install, shared by the read-only checks; tests that change a home make their own.
        if not InstallTests.shared_home:
            home = tempfile.mkdtemp(prefix="bs-install-home.")
            InstallTests.shared_home = os.path.realpath(home)
            self.install(InstallTests.shared_home, seed=True)
            # Re-install through the installed copy: it finds the repo it came from.
            self.install(InstallTests.shared_home, argv0=[os.path.join(InstallTests.shared_home, ".bootstrap", "cli", "bs")])
        self.home = InstallTests.shared_home

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.shared_home:
            shutil.rmtree(cls.shared_home, ignore_errors=True)
            cls.shared_home = ""

    def make_home(self, hosts: tuple[str, ...]) -> str:
        home = self.mkdtemp("home.")
        for d in hosts:
            os.makedirs(os.path.join(home, d))
        return home

    def install(
        self,
        home: str,
        seed: bool = False,
        argv0: list[str] | None = None,
        path: str = "",
        extra_env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        for d in (".gemini", ".claude", ".codex", ".pi") if seed else ():
            os.makedirs(os.path.join(home, d), exist_ok=True)
        env = {k: v for k, v in self.env.items() if k != "BS_HOME"}
        env["HOME"] = home
        if path:
            env["PATH"] = path
        if extra_env:
            env.update(extra_env)
        if seed:
            # The user's own role settings and state under ~/.bootstrap, preserved across bs install.
            self.write(f"{home}/.bootstrap/models.env", 'BS_IMPLEMENTER="codex:override-model"\nBS_REVIEWER_HIGH="agy:override-high"\n')
            self.write(f"{home}/.bootstrap/state/runs/sample.json", '{"reviewed_head":"abc"}\n')
            # Legacy ~/.local/bin/bs symlink from pre-~/.bootstrap install should be upgraded cleanly.
            os.makedirs(f"{home}/.local/bin", exist_ok=True)
            os.symlink(f"{home}/.local/share/bootstrap/cli/bs", f"{home}/.local/bin/bs")
            # Leftovers of an earlier install next to the user's own entries.
            for d in (".claude/skills/bs-dropped", ".claude/skills/own-skill", ".pi/agent/skills/bs-dropped", ".bootstrap/flows/stale-flow"):
                os.makedirs(f"{home}/{d}")
            for f in (
                ".pi/agent/prompts/bs-dropped.md", ".pi/agent/prompts/own.md",
                ".bootstrap/stale-doc.md", ".bootstrap/cli/bs_cli/stale.py",
                ".bootstrap/roles/role-stale.md", ".bootstrap/flows/stale-flow/workflow.json",
                ".bootstrap/cli/models.env",
            ):
                self.write(f"{home}/{f}", "")
        cmd = argv0 + ["install"] if argv0 else [os.path.join(REPO_DIR, "install.sh")]
        res = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res

    @property
    def share(self) -> str:
        return os.path.join(self.home, ".bootstrap")

    def installed(self, *parts: str) -> str:
        return self.read(os.path.join(self.share, *parts))

    # -- what gets installed -------------------------------------------------

    def test_stale_entries_removed_and_own_kept(self) -> None:
        for rel in (
            ".claude/skills/bs-dropped", ".pi/agent/prompts/bs-dropped.md", ".pi/agent/skills/bs-dropped", ".bootstrap/stale-doc.md",
            ".bootstrap/cli/bs_cli/stale.py", ".bootstrap/roles/role-stale.md", ".bootstrap/flows/stale-flow",
            ".bootstrap/cli/models.env",
        ):
            self.assertFalse(os.path.lexists(os.path.join(self.home, rel)), rel)
        for rel in (".claude/skills/own-skill", ".pi/agent/prompts/own.md", ".bootstrap/models.env", ".bootstrap/state/runs/sample.json"):
            self.assertTrue(os.path.lexists(os.path.join(self.home, rel)), rel)
        self.assertEqual(os.readlink(os.path.join(self.home, ".local", "bin", "bs")), os.path.join(self.share, "cli", "bs"))

    def test_files_mirror_the_repo(self) -> None:
        self.assertEqual(md_names(os.path.join(self.share, "roles")), md_names(os.path.join(WORKFLOWS, "roles")))
        self.assertEqual(md_names(self.share), md_names(os.path.join(WORKFLOWS, "shared")))
        self.assertEqual(tree_files(os.path.join(self.share, "flows")), tree_files(os.path.join(WORKFLOWS, "flows")))
        self.assertEqual(tree_files(os.path.join(self.share, "scaffold")), tree_files(os.path.join(REPO_DIR, "scaffold")))
        want_py = {n for n in os.listdir(os.path.join(CLI_DIR, "bs_cli")) if n.endswith(".py")}
        self.assertEqual(set(os.listdir(os.path.join(self.share, "cli", "bs_cli"))), want_py)
        self.assertTrue(os.access(os.path.join(self.share, "cli", "bs"), os.X_OK))
        link = os.path.join(self.home, ".local", "bin", "bs")
        self.assertTrue(os.path.islink(link) and os.access(link, os.X_OK))

    def test_skills_for_every_host(self) -> None:
        h = self.home
        for s in SKILLS:
            for rel in (
                f".gemini/config/skills/{s}/SKILL.md", f".claude/skills/{s}/SKILL.md",
                f".codex/skills/{s}/SKILL.md", f".pi/agent/skills/{s}/SKILL.md", f".pi/agent/prompts/{s}.md",
            ):
                self.assertTrue(os.path.isfile(os.path.join(h, rel)), rel)
        pi = self.read(f"{h}/.pi/agent/prompts/bs-review.md")
        self.assertIn("Load the bs-review skill", pi)
        self.assertIn("$ARGUMENTS", pi)
        self.assertFalse(os.path.exists(f"{h}/.claude/commands"), "Claude Code lists skills as slash commands itself")

    def test_paths_json(self) -> None:
        paths = json.loads(self.installed("cli", "paths.json"))
        self.assertEqual(paths["source"], os.path.realpath(REPO_DIR))
        self.assertEqual(paths["scaffold_dir"], os.path.join(self.share, "scaffold"))
        for brief in md_names(os.path.join(WORKFLOWS, "roles")):
            self.assertEqual(paths["docs"][brief[:-3]], os.path.join(self.share, "roles", brief))
        self.assertEqual(sorted(paths["hosts"]), ["agy", "claude", "codex", "pi"])
        self.assertEqual(paths["skills"], paths["hosts"]["claude"])

    def test_models_and_installed_cli(self) -> None:
        bs = os.path.join(self.share, "cli", "bs")
        env = {**self.env, "BS_HOME": self.share}

        def resolve(*args: str) -> list[str]:
            return subprocess.run([bs, "role", "resolve", *args], env=env, text=True, capture_output=True).stdout.splitlines()

        self.assertEqual(subprocess.run([bs, "schema", "--validate"], env=env, capture_output=True).returncode, 0)
        self.assertIn("MODEL=override-model", resolve("--host", "claude", "--role", "implementer", "--reachable", "codex"))
        self.assertIn("MODEL=override-high", resolve("--host", "claude", "--role", "reviewer", "--tier", "high", "--reachable", "agy"))
        # A changed user file applies on the next run, without reinstalling.
        alt = self.mkdtemp("bs-home.")
        self.write(os.path.join(alt, "models.env"), 'BS_IMPLEMENTER="codex:edited-model"\n')
        env["BS_HOME"] = alt
        self.assertIn("MODEL=edited-model", resolve("--host", "claude", "--role", "implementer", "--reachable", "codex"))

    def test_installed_init_and_sync_use_installed_scaffold(self) -> None:
        bs = os.path.join(self.share, "cli", "bs")
        target = os.path.join(self.sandbox, "from-installed")
        env = {**self.env, "HOME": self.home}
        self.assertEqual(subprocess.run([bs, "init", target], env=env, capture_output=True).returncode, 0)
        self.assertEqual(subprocess.run([bs, "sync", "--check", target], env=env, capture_output=True).returncode, 0)

    def test_only_detected_hosts_and_user_binary_kept(self) -> None:
        home = self.make_home(hosts=(".claude",))
        user_bs = self.write(os.path.join(home, ".local", "bin", "bs"), "#!/bin/sh\necho mine\n", 0o755)
        tools = self.mkdtemp("tools.")
        for tool in ("bash", "dirname", "python3", "git"):
            os.symlink(shutil.which(tool), os.path.join(tools, tool))
        self.install(home, path=tools)
        self.assertTrue(os.path.isfile(f"{home}/.claude/skills/bs-plan/SKILL.md"))
        for absent in (".gemini", ".codex", ".pi"):
            self.assertFalse(os.path.exists(os.path.join(home, absent)), absent)
        self.assertFalse(os.path.islink(user_bs), "a user's own ~/.local/bin/bs is never replaced")
        self.assertEqual(sorted(json.loads(self.read(f"{home}/.bootstrap/cli/paths.json"))["hosts"]), ["claude"])

    def test_bs_home_normalization_and_symlink_upgrades(self) -> None:
        # 1. Trailing slash, tilde, and relative BS_HOME all normalize to absolute paths and update ~/.local/bin/bs cleanly.
        home = self.make_home(hosts=(".claude",))
        work = self.mkdtemp("cwd.")
        custom = os.path.join(self.sandbox, "custom-bs")
        os.makedirs(os.path.join(home, ".local", "bin"), exist_ok=True)
        link = os.path.join(home, ".local", "bin", "bs")
        os.symlink(os.path.join(custom, "cli", "old-bs"), link)
        self.install(home, extra_env={"BS_HOME": custom + os.sep})
        self.assertEqual(os.readlink(link), os.path.join(custom, "cli", "bs"))
        self.install(home, extra_env={"BS_HOME": custom + os.sep})
        self.assertEqual(os.readlink(link), os.path.join(custom, "cli", "bs"))

        self.install(home, extra_env={"BS_HOME": "~/my-bs"}, cwd=work)
        want_tilde = os.path.join(home, "my-bs")
        self.assertFalse(os.path.exists(os.path.join(work, "~")), "must not create literal ~ dir in CWD")
        self.assertTrue(os.path.isfile(os.path.join(want_tilde, "cli", "bs")))
        self.assertIn(want_tilde, self.read(os.path.join(home, ".claude", "skills", "bs-run", "SKILL.md")))

        self.install(home, extra_env={"BS_HOME": "./rel-bs"}, cwd=work)
        want_rel = os.path.join(work, "rel-bs")
        self.assertEqual(json.loads(self.read(os.path.join(want_rel, "cli", "paths.json")))["share_dir"], want_rel)
        self.assertIn(want_rel, self.read(os.path.join(home, ".claude", "skills", "bs-run", "SKILL.md")))

        # 2. Upgrading from a custom XDG_DATA_HOME install and moving from default ~/.bootstrap to custom BS_HOME both relink ~/.local/bin/bs.
        home2 = self.make_home(hosts=(".claude",))
        link2 = os.path.join(home2, ".local", "bin", "bs")
        os.makedirs(os.path.dirname(link2), exist_ok=True)
        old_xdg = os.path.join(self.sandbox, "old-xdg")
        os.symlink(os.path.join(old_xdg, "bootstrap", "cli", "bs"), link2)
        self.install(home2, extra_env={"XDG_DATA_HOME": old_xdg})
        self.assertEqual(os.readlink(link2), os.path.join(home2, ".bootstrap", "cli", "bs"))
        moved = os.path.join(self.sandbox, "moved-bs")
        self.install(home2, extra_env={"BS_HOME": moved})
        self.assertEqual(os.readlink(link2), os.path.join(moved, "cli", "bs"))

    # -- integrity of what agents read --------------------------------------

    def installed_texts(self) -> dict[str, str]:
        out = {}
        for root in (self.share, os.path.join(self.home, ".claude")):
            for d, _, files in os.walk(root):
                for f in files:
                    if f.endswith((".md", ".json")):
                        out[os.path.join(d, f)] = self.read(os.path.join(d, f))
        return out

    def test_placeholders_rendered_and_paths_resolve(self) -> None:
        missing = []
        for path, text in self.installed_texts().items():
            self.assertNotIn("{{BS_", text, path)
            for ref in re.findall(re.escape(self.home) + r"/[^`\"' )\n]+", text):
                ref = ref.rstrip(".,:;")
                if (ref.endswith(".md") or ref.endswith("/cli/bs")) and not os.path.exists(ref):
                    missing.append(f"{path}: {ref}")
        self.assertEqual(missing, [])
        cli = os.path.join(self.share, "cli", "bs")
        for doc in ("conventions-core.md", "conventions-writer.md"):
            self.assertIn(cli, self.installed(doc))

    def test_every_bs_command_in_docs_exists(self) -> None:
        """Every `"<cli>" <domain> [<sub>]` in skills, docs, roles, and flows names a real command."""
        refs: set[tuple[str, str, str]] = set()
        sources = glob.glob(os.path.join(WORKFLOWS, "**", "*.md"), recursive=True) + glob.glob(os.path.join(WORKFLOWS, "flows", "*", "workflow.json"))
        for src in sources:
            for m in re.finditer(r'(?:\{\{BS_CLI\}\}|\{cli\})[\\"]*\s+([a-z][\w-]*)(?:\s+([a-z][\w-]*))?', self.read(src)):
                refs.add((os.path.relpath(src, REPO_DIR), m.group(1), m.group(2) or ""))
        self.assertGreater(len(refs), 20)
        usage: dict[str, str] = {}
        bad = []
        for src, domain, sub in sorted(refs):
            if domain not in _DISPATCH:
                bad.append(f"{src}: bs {domain}")
                continue
            if sub:
                if domain not in usage:
                    res = subprocess.run([BS, domain], cwd=self.sandbox, env=self.env, text=True, capture_output=True)
                    usage[domain] = res.stdout + res.stderr
                if not re.search(rf"(?<![\w-]){re.escape(sub)}(?![\w-])", usage[domain]):
                    bad.append(f"{src}: bs {domain} {sub}")
        self.assertEqual(bad, [])

    def test_cross_file_contracts(self) -> None:
        pr_flow = self.read(os.path.join(WORKFLOWS, "flows", "pr", "workflow.json"))
        for gate in ("PASSED", "BLOCKED_BY_DEFECTS", "BLOCKED_BY_CI"):
            self.assertIn(gate, pr_flow, "pr workflow and review_state.py agree on gate names")
        self.assertIn(review_state.FIX_SUBJECT_SUFFIX, self.read(os.path.join(WORKFLOWS, "roles", "role-defect-fixer.md")), "fixer writes the subject review_state.py reads")
        # bs-run drives any workflow, so it must not name a built-in workflow's roles or flags.
        bs_run = self.read(os.path.join(WORKFLOWS, "skills", "bs-run", "SKILL.md"))
        for leaked in ("role-implementer.md", "role-defect-fixer.md", "role-verifier.md", "role-reviewer.md", "phase-implementer", "--triage-status", "--pass2-status", "--user-granted", "--auto", "bs-loop", "bs-exec"):
            self.assertNotIn(leaked, bs_run)

    def test_tagged_doc_references_resolve(self) -> None:
        """Every `**Name** (doc)` reference resolves to a heading or bold anchor in the named doc."""
        docs = {os.path.basename(p)[:-3]: p for p in glob.glob(os.path.join(WORKFLOWS, "shared", "*.md")) + glob.glob(os.path.join(WORKFLOWS, "roles", "*.md"))}
        docs["AGENTS.md"] = os.path.join(REPO_DIR, "scaffold", "AGENTS.md")
        docs.update({s: os.path.join(WORKFLOWS, "skills", s, "SKILL.md") for s in SKILLS})
        anchors = {}
        for name, path in docs.items():
            text = self.read(path)
            found = {m.strip() for m in re.findall(r"^#{1,4}\s+(.+?)\s*$", text, re.M)}
            found |= {m.strip().rstrip(":") for m in re.findall(r"(?:^|\n)\s*(?:[-*]|\d+\.)?\s*\*\*([^*\n]+?)\*\*(?:[: (]|$)", text)}
            found |= {m.strip().rstrip(":") for m in re.findall(r"^\|\s*\*\*([^*\n]+?)\*\*", text, re.M)}
            anchors[name] = found
        errors, count = [], 0
        sources = [p for n, p in docs.items() if n != "AGENTS.md"] + glob.glob(os.path.join(WORKFLOWS, "flows", "*", "rules.md"))
        for path in sources:
            for lineno, line in enumerate(self.read(path).splitlines(), 1):
                for label, tag in re.findall(r"\*\*([^*\n]+?)\*\*\s+\(([A-Za-z0-9._-]+)\)", line):
                    if tag == "terminal":
                        continue
                    count += 1
                    if tag not in docs or label.strip() not in anchors[tag]:
                        errors.append(f"{os.path.relpath(path, REPO_DIR)}:{lineno}: **{label}** ({tag})")
        self.assertGreater(count, 0)
        self.assertEqual(errors, [])

    def test_word_budget(self) -> None:
        paths = [os.path.join(WORKFLOWS, "skills", s, "SKILL.md") for s in SKILLS]
        paths += glob.glob(os.path.join(WORKFLOWS, "shared", "*.md")) + glob.glob(os.path.join(WORKFLOWS, "roles", "*.md"))
        paths += glob.glob(os.path.join(WORKFLOWS, "flows", "*", "rules.md"))
        words = sum(len(self.read(p).split()) for p in paths)
        words += len(self.read(os.path.join(REPO_DIR, "scaffold", "AGENTS.md")).split("\n# Part 2")[0].split())
        self.assertLessEqual(words, DOC_WORD_BUDGET, f"skills, shared docs, roles, flow rules, AGENTS.md Part 1: {words}/{DOC_WORD_BUDGET} words")


if __name__ == "__main__":
    unittest.main()
