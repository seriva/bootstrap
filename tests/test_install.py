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
            self.install(InstallTests.shared_home, argv0=[os.path.join(InstallTests.shared_home, ".local", "share", "bootstrap", "cli", "bs")])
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

    def install(self, home: str, seed: bool = False, argv0: list[str] | None = None, path: str = "") -> subprocess.CompletedProcess[str]:
        for d in (".gemini", ".claude", ".codex", ".pi") if seed else ():
            os.makedirs(os.path.join(home, d), exist_ok=True)
        env = {**self.env, "HOME": home, "XDG_CONFIG_HOME": f"{home}/.config", "XDG_DATA_HOME": f"{home}/.local/share"}
        if path:
            env["PATH"] = path
        if seed:
            # A local model override: replaces the chosen defaults, leaves the others alone, empty disables fix escalation.
            self.write(f"{home}/.config/bootstrap/models.env", 'BS_MODEL_CODEX="override-model"\nBS_FIX_MODEL_AGY="override-fix"\nBS_FIX_MODEL_CODEX=""\n')
            # Leftovers of an earlier install next to the user's own entries.
            for d in (".claude/skills/bs-dropped", ".claude/skills/own-skill", ".pi/agent/skills/bs-dropped", ".local/share/bootstrap/flows/stale-flow"):
                os.makedirs(f"{home}/{d}")
            for f in (
                ".pi/agent/prompts/bs-dropped.md", ".pi/agent/prompts/own.md",
                ".local/share/bootstrap/stale-doc.md", ".local/share/bootstrap/cli/bs_cli/stale.py",
                ".local/share/bootstrap/roles/role-stale.md", ".local/share/bootstrap/flows/stale-flow/workflow.json",
            ):
                self.write(f"{home}/{f}", "")
        cmd = argv0 + ["install"] if argv0 else [os.path.join(REPO_DIR, "install.sh")]
        res = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res

    @property
    def share(self) -> str:
        return os.path.join(self.home, ".local", "share", "bootstrap")

    def installed(self, *parts: str) -> str:
        return self.read(os.path.join(self.share, *parts))

    # -- what gets installed -------------------------------------------------

    def test_stale_entries_removed_and_own_kept(self) -> None:
        for rel in (
            ".claude/skills/bs-dropped", ".pi/agent/prompts/bs-dropped.md", ".pi/agent/skills/bs-dropped", ".local/share/bootstrap/stale-doc.md",
            ".local/share/bootstrap/cli/bs_cli/stale.py", ".local/share/bootstrap/roles/role-stale.md", ".local/share/bootstrap/flows/stale-flow",
        ):
            self.assertFalse(os.path.lexists(os.path.join(self.home, rel)), rel)
        for rel in (".claude/skills/own-skill", ".pi/agent/prompts/own.md"):
            self.assertTrue(os.path.lexists(os.path.join(self.home, rel)), rel)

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
        models = self.installed("cli", "models.env")
        defaults: dict[str, str] = {}
        for line in self.read(os.path.join(WORKFLOWS, "shared", "models.env")).splitlines():
            m = re.match(r'^(BS_\w+)="(.*)"$', line)
            if m:
                defaults[m.group(1)] = m.group(2)
        self.assertIn('BS_MODEL_CODEX="override-model"', models)
        self.assertIn('BS_FIX_MODEL_AGY="override-fix"', models)
        self.assertIn('BS_FIX_MODEL_CODEX="none"', models, "empty fix model renders as none")
        self.assertIn(f'BS_MODEL_CLAUDE="{defaults["BS_MODEL_CLAUDE"]}"', models)
        self.assertIn(f'BS_FIX_MODEL_CLAUDE="{defaults["BS_FIX_MODEL_CLAUDE"]}"', models)

        bs = os.path.join(self.share, "cli", "bs")
        self.assertEqual(subprocess.run([bs, "schema", "--validate"], env=self.env, capture_output=True).returncode, 0)
        out = subprocess.run([bs, "role", "resolve", "--host", "agy", "--host-model", "gemini-4-hydrogen", "--role", "fixer", "--reachable", "agy"], env=self.env, text=True, capture_output=True).stdout
        self.assertIn("MODEL=override-fix", out.splitlines())
        out = subprocess.run([bs, "role", "resolve", "--host", "claude", "--role", "fixer", "--implementer", "codex", "--reachable", "codex"], env=self.env, text=True, capture_output=True).stdout
        self.assertIn("MODEL=override-model", out.splitlines(), "disabled fix model keeps the normal one")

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
        self.assertEqual(sorted(json.loads(self.read(f"{home}/.local/share/bootstrap/cli/paths.json"))["hosts"]), ["claude"])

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
        loop = self.read(os.path.join(WORKFLOWS, "flows", "loop", "workflow.json"))
        for gate in ("PASSED", "BLOCKED_BY_DEFECTS", "BLOCKED_BY_CI"):
            self.assertIn(gate, loop, "loop workflow and review_state.py agree on gate names")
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
