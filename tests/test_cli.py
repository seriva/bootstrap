#!/usr/bin/env python3
"""Unit and integration tests for the unified `bs` CLI, workflow schema, state engine, and prompt builder."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI_DIR = os.path.join(REPO_DIR, "workflows", "cli")
BS_BIN = os.path.join(CLI_DIR, "bs")

if CLI_DIR not in sys.path:
    sys.path.insert(0, CLI_DIR)

from bs_cli import schema  # noqa: E402


def _make_fake_gh(bin_dir: str, fake_dir: str) -> None:
    os.makedirs(bin_dir, exist_ok=True)
    os.makedirs(fake_dir, exist_ok=True)
    gh_path = os.path.join(bin_dir, "gh")
    with open(gh_path, "w", encoding="utf-8") as f:
        f.write(
            f"""#!/usr/bin/env python3
import json, os, sys
fake_dir = {fake_dir!r}
args = sys.argv[1:]
with open(os.path.join(fake_dir, "calls"), "a", encoding="utf-8") as cf:
    cf.write(" ".join(args) + "\\n")

def pr_file(branch):
    safe = branch.replace("/", "_")
    p = os.path.join(fake_dir, f"pr-{{safe}}.json")
    if os.path.exists(p):
        return p
    return os.path.join(fake_dir, "pr-view.json")

def find_arg(flag):
    for idx, tok in enumerate(args):
        if tok == flag and idx + 1 < len(args):
            return args[idx + 1]
    return ""

if len(args) >= 2 and args[0] == "pr":
    sub = args[1]
    if sub == "view":
        err = os.path.join(fake_dir, "pr-view.err")
        if os.path.exists(err):
            sys.stderr.write(open(err, encoding="utf-8").read())
            sys.exit(1)
        branch = args[2] if len(args) > 2 and not args[2].startswith("-") else ""
        vp = pr_file(branch)
        if not os.path.exists(vp):
            sys.stderr.write("no pull requests found for branch\\n")
            sys.exit(1)
        if "--jq" in args and "mergeable" in args:
            sys.stdout.write("MERGEABLE\\n")
        else:
            sys.stdout.write(open(vp, encoding="utf-8").read() + "\\n")
        sys.exit(0)
    if sub == "create":
        head = find_arg("--head") or "HEAD"
        base = find_arg("--base") or "main"
        body_file = find_arg("--body-file")
        body = open(body_file, encoding="utf-8").read() if body_file else find_arg("--body")
        safe = head.replace("/", "_")
        vp = os.path.join(fake_dir, f"pr-{{safe}}.json")
        with open(vp, "w", encoding="utf-8") as pf:
            json.dump({{
                "state": "OPEN",
                "isDraft": "--draft" in args,
                "baseRefName": base,
                "body": body,
                "commits": [],
            }}, pf)
        sys.stdout.write("https://github.com/test/repo/pull/1\\n")
        sys.exit(0)
    if sub == "edit":
        branch = args[2] if len(args) > 2 and not args[2].startswith("-") else ""
        vp = pr_file(branch)
        body_file = find_arg("--body-file")
        body = open(body_file, encoding="utf-8").read() if body_file else find_arg("--body")
        with open(vp, encoding="utf-8") as rf:
            data = json.load(rf)
        data["body"] = body
        with open(vp, "w", encoding="utf-8") as wf:
            json.dump(data, wf)
        sys.exit(0)
    if sub == "ready":
        branch = args[2] if len(args) > 2 and not args[2].startswith("-") else ""
        vp = pr_file(branch)
        with open(vp, encoding="utf-8") as rf:
            data = json.load(rf)
        data["isDraft"] = False
        with open(vp, "w", encoding="utf-8") as wf:
            json.dump(data, wf)
        sys.exit(0)
    if sub == "comment":
        body_file = find_arg("--body-file")
        body = open(body_file, encoding="utf-8").read() if body_file else find_arg("--body")
        with open(os.path.join(fake_dir, "comments.log"), "a", encoding="utf-8") as lf:
            lf.write(body + "\\n---\\n")
        sys.exit(0)
    if sub == "checks":
        if "--json" in args:
            sys.stdout.write("pass\\ttest\\n")
        sys.exit(0)
    if sub == "merge":
        branch = args[2] if len(args) > 2 and not args[2].startswith("-") else ""
        vp = pr_file(branch)
        if os.path.exists(vp):
            with open(vp, encoding="utf-8") as rf:
                data = json.load(rf)
            data["state"] = "MERGED"
            data["isDraft"] = False
            with open(vp, "w", encoding="utf-8") as wf:
                json.dump(data, wf)
        sys.exit(0)
sys.stderr.write("unexpected gh call\\n")
sys.exit(64)
"""
        )
    os.chmod(gh_path, os.stat(gh_path).st_mode | stat.S_IXUSR)


class SchemaTests(unittest.TestCase):
    def test_validate_schemas_passes_in_repo(self) -> None:
        errors = schema.validate_schemas()
        self.assertEqual(errors, [])

    def test_cli_schema_validate_and_exports(self) -> None:
        res = subprocess.run([BS_BIN, "schema", "--validate"], text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("VALID workflows=exec,local-loop,loop,review", res.stdout)

        jres = subprocess.run([BS_BIN, "schema", "--workflow", "loop", "--format", "json"], text=True, capture_output=True)
        self.assertEqual(jres.returncode, 0, jres.stderr)
        data = json.loads(jres.stdout)
        self.assertEqual(data["name"], "loop")
        self.assertEqual(data["start_state"], "preflight")
        self.assertIn("pass1_review", data["states"])
        self.assertNotIn("source_dir", data)

        mres = subprocess.run([BS_BIN, "schema", "--workflow", "exec", "--format", "mermaid"], text=True, capture_output=True)
        self.assertEqual(mres.returncode, 0, mres.stderr)
        self.assertIn("flowchart TD", mres.stdout)
        self.assertIn("finalize_plan", mres.stdout)

    def test_validate_detects_missing_role_doc(self) -> None:
        bad_paths = {"docs": {}, "flows_dir": os.path.join(REPO_DIR, "workflows", "flows")}
        errors = schema.validate_schemas(paths=bad_paths)
        self.assertTrue(any("role doc" in e for e in errors))

    def test_validate_rejects_reserved_output_keys(self) -> None:
        # Regression: review's NOTE=last-commit was silently overwritten by role routing's NOTE.
        with tempfile.TemporaryDirectory(prefix="bs-schema.") as td:
            path = os.path.join(td, "reserved.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "name": "reserved",
                        "start_state": "s0",
                        "emit_optional": {"NOTE": "{note}"},
                        "states": {
                            "s0": {
                                "action": "evaluate",
                                "emit": {"MODEL": "x"},
                                "transitions": [{"trigger": "go", "target": "s1", "when": {"x": True}, "set": {"VIA": "y"}}],
                            },
                            "s1": {"action": "stop", "terminal": True, "next": "done"},
                        },
                    },
                    f,
                )
            res = subprocess.run([BS_BIN, "schema", "--schema", path, "--validate"], text=True, capture_output=True)
            self.assertEqual(res.returncode, 4)
            for key in ("NOTE", "MODEL", "VIA"):
                self.assertIn(f"output key '{key}' is reserved", res.stderr)

    def test_validate_rejects_states_bs_next_never_emits(self) -> None:
        # Regression: exec's phase_gate/ask_ci_skipped were reachable only through transitions without
        # `when`, so the skipped-CI safeguard never ran. Terminal states may end a manual step.
        with tempfile.TemporaryDirectory(prefix="bs-schema.") as td:
            path = os.path.join(td, "dead.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "name": "dead",
                        "start_state": "s0",
                        "states": {
                            "s0": {
                                "action": "evaluate",
                                "transitions": [{"trigger": "go", "target": "work", "when": {"x": True}}],
                            },
                            "work": {
                                "action": "run_command",
                                "next": "work",
                                "transitions": [{"trigger": "done", "target": "gate"}],
                            },
                            "gate": {
                                "action": "ask_user",
                                "next": "ask",
                                "transitions": [{"trigger": "ok", "target": "end"}],
                            },
                            "end": {"action": "stop", "terminal": True, "next": "done"},
                        },
                    },
                    f,
                )
            res = subprocess.run([BS_BIN, "schema", "--schema", path, "--validate"], text=True, capture_output=True)
            self.assertEqual(res.returncode, 4)
            self.assertIn("dead.gate: only reachable through transitions without `when`", res.stderr)
            self.assertNotIn("dead.end:", res.stderr)
            self.assertNotIn("dead.work:", res.stderr)

    def test_custom_schema_validation_and_execution(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bs-schema.") as td:
            bad_path = os.path.join(td, "bad.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "name": "bad",
                        "start_state": "s0",
                        "states": {
                            "s0": {
                                "action": "evaluate",
                                "transitions": [{"trigger": "go", "target": "missing", "when": {"x": {"bogus_op": 1}}}],
                            }
                        },
                    },
                    f,
                )
            bad_res = subprocess.run([BS_BIN, "schema", "--schema", bad_path, "--validate"], text=True, capture_output=True)
            self.assertEqual(bad_res.returncode, 4)
            self.assertIn("next:", bad_res.stderr)

            # Invalid rules type (must be list of non-empty strings) fails with exit 4
            bad_rules_path = os.path.join(td, "bad-rules.json")
            with open(bad_rules_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "name": "bad-rules",
                        "start_state": "s0",
                        "rules": [""],
                        "states": {"s0": {"action": "stop", "terminal": True, "next": "done"}},
                    },
                    f,
                )
            bad_rules_res = subprocess.run([BS_BIN, "schema", "--schema", bad_rules_path, "--validate"], text=True, capture_output=True)
            self.assertEqual(bad_rules_res.returncode, 4)
            self.assertIn(".rules must be a list of non-empty strings", bad_rules_res.stderr)

            # Custom modified loop schema proves `bs next` executes JSON transitions directly
            custom_path = os.path.join(td, "custom-loop.json")
            with open(os.path.join(REPO_DIR, "workflows", "flows", "loop", "workflow.json"), "r", encoding="utf-8") as f:
                loop_data = json.load(f)
            loop_data["states"]["custom_gate"] = {
                "description": "Custom schema state",
                "action": "stop",
                "terminal": True,
                "next": "custom schema took over for {branch}",
            }
            loop_data["states"]["preflight"]["transitions"].insert(
                0,
                {
                    "trigger": "custom_override",
                    "target": "custom_gate",
                    "when": {"branch": "feat/custom-hook"},
                },
            )
            with open(custom_path, "w", encoding="utf-8") as f:
                json.dump(loop_data, f)

            bin_dir = os.path.join(td, "bin")
            fake_dir = os.path.join(td, "fake-gh")
            _make_fake_gh(bin_dir, fake_dir)
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env['PATH']}"
            env["XDG_STATE_HOME"] = os.path.join(td, "xdg-state")
            res = subprocess.run(
                [BS_BIN, "--json", "next", "--schema", custom_path, "--branch", "feat/custom-hook"],
                cwd=REPO_DIR,
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out["STATE"], "custom_gate")
            self.assertEqual(out["next"], "custom schema took over for feat/custom-hook")

            # Unknown or retired bundle-alias facts provider fails validation cleanly (exit 4)
            for bad_fact in ("bogus", "loop"):
                bad_facts_path = os.path.join(td, f"bad-facts-{bad_fact}.json")
                with open(bad_facts_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "schema_version": 1,
                            "name": f"weird-{bad_fact}",
                            "facts": bad_fact,
                            "start_state": "s0",
                            "states": {"s0": {"action": "stop", "terminal": True, "next": "done"}},
                        },
                        f,
                    )
                bf_res = subprocess.run([BS_BIN, "schema", "--schema", bad_facts_path, "--validate"], text=True, capture_output=True)
                self.assertEqual(bf_res.returncode, 4)
                self.assertIn("facts provider", bf_res.stderr)

            # Missing rules_ref file or section fails validation cleanly (exit 4)
            for label, wf_name, ref in (
                ("missing-file", "missing-file", "does-not-exist.md#sec"),
                ("missing-sec", "loop", "rules.md#no-such-section"),
            ):
                bad_ref_path = os.path.join(td, f"bad-{label}.json")
                with open(bad_ref_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "schema_version": 1,
                            "name": wf_name,
                            "facts": ["none"],
                            "rules_ref": ref,
                            "start_state": "s0",
                            "states": {"s0": {"action": "stop", "terminal": True, "next": "done"}},
                        },
                        f,
                    )
                br_res = subprocess.run([BS_BIN, "schema", "--schema", bad_ref_path, "--validate"], text=True, capture_output=True)
                self.assertEqual(br_res.returncode, 4)
                self.assertIn("rules", br_res.stderr.lower())

            # Invalid verify mode fails validation cleanly (exit 4)
            bad_verify_path = os.path.join(td, "bad-verify.json")
            with open(bad_verify_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "name": "bad-verify",
                        "facts": ["none"],
                        "start_state": "s0",
                        "states": {"s0": {"action": "stop", "terminal": True, "verify": "bogus", "next": "done"}},
                    },
                    f,
                )
            bv_res = subprocess.run([BS_BIN, "schema", "--schema", bad_verify_path, "--validate"], text=True, capture_output=True)
            self.assertEqual(bv_res.returncode, 4)
            self.assertIn("invalid verify mode", bv_res.stderr)

    def test_meta_schema_matches_schema_constants_and_builtins(self) -> None:
        meta_path = os.path.join(REPO_DIR, "workflows", "flows", "workflow.schema.json")
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

        defs = meta["$defs"]
        self.assertEqual(set(defs["factProvider"]["enum"]), schema.VALID_FACT_PROVIDERS)
        self.assertEqual(set(defs["state"]["properties"]["action"]["enum"]), schema.VALID_ACTIONS)
        self.assertEqual(set(defs["state"]["properties"]["verify"]["enum"]), schema.VALID_VERIFY_MODES - {""})
        self.assertEqual(set(defs["whenCondition"]["properties"].keys()), schema.VALID_WHEN_OPS)
        for scope in (meta["properties"], defs["state"]["properties"]):
            for key in ("emit", "emit_optional"):
                self.assertEqual(set(scope[key]["propertyNames"]["not"]["enum"]), schema.RESERVED_OUTPUT_KEYS)

        top_keys = set(meta["properties"].keys())
        state_keys = set(defs["state"]["properties"].keys())
        trans_keys = set(defs["transition"]["properties"].keys())
        when_ops = set(defs["whenCondition"]["properties"].keys())

        flows_dir = os.path.join(REPO_DIR, "workflows", "flows")
        for flow_name in sorted(os.listdir(flows_dir)):
            wf_path = os.path.join(flows_dir, flow_name, "workflow.json")
            if not os.path.isfile(wf_path):
                continue
            with open(wf_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data.get("$schema"), "../workflow.schema.json", flow_name)
            self.assertTrue(set(data.keys()) <= top_keys, f"{flow_name}: unknown top-level keys {set(data.keys()) - top_keys}")
            for st_name, st in data["states"].items():
                self.assertTrue(set(st.keys()) <= state_keys, f"{flow_name}.{st_name}: unknown keys {set(st.keys()) - state_keys}")
                for tr in st.get("transitions", []):
                    self.assertTrue(set(tr.keys()) <= trans_keys, f"{flow_name}.{st_name}: unknown transition keys {set(tr.keys()) - trans_keys}")
                    if isinstance(tr.get("when"), dict):
                        for cond in tr["when"].values():
                            if isinstance(cond, dict):
                                self.assertTrue(set(cond.keys()) <= when_ops, f"{flow_name}.{st_name}: unknown when ops {set(cond.keys()) - when_ops}")


class WorkflowEngineAndPromptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="bs-test-cli.")
        self.repo = os.path.join(self.tmp, "repo")
        self.bin_dir = os.path.join(self.tmp, "bin")
        self.fake_dir = os.path.join(self.tmp, "fake-gh")
        self.state_home = os.path.join(self.tmp, "xdg-state")
        _make_fake_gh(self.bin_dir, self.fake_dir)

        self.env = os.environ.copy()
        self.env["PATH"] = f"{self.bin_dir}:{self.env['PATH']}"
        self.env["XDG_STATE_HOME"] = self.state_home
        self.env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["GIT_AUTHOR_NAME"] = "test"
        self.env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
        self.env["GIT_COMMITTER_NAME"] = "test"
        self.env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"

        os.makedirs(self.repo)
        self._git("init", "-q")
        self._git("branch", "-M", "main")
        with open(os.path.join(self.repo, "README.md"), "w", encoding="utf-8") as f:
            f.write("# Test\n")
        self._git("add", "README.md")
        self._git("commit", "-q", "-m", "init")
        self._git("update-ref", "refs/remotes/origin/main", "HEAD")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _git(self, *args: str) -> str:
        res = subprocess.run(["git", *args], cwd=self.repo, env=self.env, text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, f"git {' '.join(args)} failed: {res.stderr}")
        return res.stdout.strip()

    def _bs(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([BS_BIN, *args], cwd=self.repo, env=self.env, text=True, capture_output=True)

    def _write_pr(self, state: str, draft: bool, body: str, fixes: int = 0) -> None:
        commits = [{"messageHeadline": "feat: work"}] + [{"messageHeadline": "fix: address review feedback"}] * fixes
        with open(os.path.join(self.fake_dir, "pr-view.json"), "w", encoding="utf-8") as f:
            json.dump({"state": state, "isDraft": draft, "baseRefName": "main", "body": body, "commits": commits}, f)

    def _clear_pr(self) -> None:
        vp = os.path.join(self.fake_dir, "pr-view.json")
        if os.path.exists(vp):
            os.unlink(vp)

    def _init_bare_origin(self, repo_dir: str | None = None) -> str:
        target = repo_dir or self.repo
        bare = os.path.join(self.tmp, "origin.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True, env=self.env)
        subprocess.run(["git", "remote", "add", "origin", bare], cwd=target, check=True, env=self.env)
        subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=target, check=True, env=self.env)
        return bare

    def test_loop_next_guardrails_and_transitions(self) -> None:
        # Starting loop directly on base branch (main) must create a feature/fix branch first
        r_base = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(r_base.returncode, 0, r_base.stderr)
        self.assertEqual(json.loads(r_base.stdout)["STATE"], "create_branch")

        self._git("checkout", "-q", "-b", "feat/demo")

        # 0 commits ahead -> implement
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--host", "claude", "--reachable", "claude,agy")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "implement")
        self.assertEqual(d["ACTION"], "dispatch")
        self.assertEqual(d["VERIFY"], "writer")
        self.assertEqual(d["ROLE"], "implementer")
        self.assertEqual(d["PROVIDER"], "claude")
        self.assertTrue(any("origin/main" in rule for rule in d["RULES"]))
        self.assertTrue(any("feat/demo" in rule for rule in d["RULES"]))
        r_txt = self._bs("next", "--workflow", "loop", "--base", "main")
        self.assertEqual(r_txt.returncode, 0, r_txt.stderr)
        self.assertIn("RULE Ensure `feat/demo` exists from `origin/main`", r_txt.stdout)

        # Uncommitted edit with 0 commits -> dirty_tree
        with open(os.path.join(self.repo, "dirty.txt"), "w", encoding="utf-8") as f:
            f.write("x\n")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "dirty_tree")
        os.unlink(os.path.join(self.repo, "dirty.txt"))

        # Make an unverified commit -> must stop at verify_commits, never open_draft_pr
        with open(os.path.join(self.repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        self._git("add", "app.py")
        self._git("commit", "-q", "-m", "feat: add app")
        sha = self._git("rev-parse", "--short", "HEAD")

        # Dirty after commit -> interrupted_worker
        with open(os.path.join(self.repo, "wip.txt"), "w", encoding="utf-8") as f:
            f.write("wip\n")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "interrupted_worker")
        os.unlink(os.path.join(self.repo, "wip.txt"))

        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")

        # Bad gate line forces full-gate -> still verify_commits until mark-gated
        v = self._bs("verify", "commits", "--branch", "feat/demo", "--base", "main", "--role", "implementer", "--gate-line", "incomplete")
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertIn("GATE=full-gate", v.stdout)
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")

        # Mark gated -> unlocks open_draft_pr
        mg = self._bs("verify", "mark-gated", "--branch", "feat/demo")
        self.assertEqual(mg.returncode, 0, mg.stderr)
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "open_draft_pr")

        # Full gate line verified by worker still requires orchestrator gate + mark-gated before open_draft_pr
        with open(os.path.join(self.repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("x = 2\n")
        self._git("add", "app.py")
        self._git("commit", "-q", "-m", "feat: update app")
        sha2 = self._git("rev-parse", "--short", "HEAD")
        v2 = self._bs(
            "verify",
            "commits",
            "--branch",
            "feat/demo",
            "--base",
            "main",
            "--role",
            "implementer",
            "--since",
            sha,
            "--gate-line",
            f"Full gate: exit 0 @ {sha2} (5s)",
        )
        self.assertEqual(v2.returncode, 0, v2.stderr)
        self.assertIn("GATE=lint-and-tests", v2.stdout)
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")
        mg2 = self._bs("verify", "mark-gated", "--branch", "feat/demo")
        self.assertEqual(mg2.returncode, 0, mg2.stderr)
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "open_draft_pr")

        # PR in-review without delegate -> pending_review
        ph = "*Automated AI review & fix cycle in progress...*"
        self._write_pr("OPEN", True, f"## Review Status: {ph}")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--host", "claude")
        self.assertEqual(json.loads(r.stdout)["STATE"], "pending_review")

        # PR in-review with pairing -> pass1_review routed to agy
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--host", "claude", "--pairing", "--reachable", "claude,agy")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "pass1_review")
        self.assertEqual(d["VERIFY"], "readonly")
        self.assertEqual(d["PROVIDER"], "agy")
        self.assertTrue(any("Same-root check (Pass 1)" in rule for rule in d["RULES"]))

        # Triage outcomes
        for t_status, expected in (("clean", "finalize_followups"), ("docs-only", "docs_fast_path"), ("needs-fix", "fix_turn")):
            r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", f"triage_status={t_status}")
            self.assertEqual(json.loads(r.stdout)["STATE"], expected)

        # fix-used -> pass2_review (never fix_turn)
        state_block = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["abc1234"],"passes":["Pass 1","Fix"],"deferred":["old bug"],"gate_changes_kept":["lint: x"]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status: {ph}\n\n{state_block}", fixes=1)
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--host", "claude", "--reachable", "claude")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "pass2_review")
        self.assertEqual(d["PASS"], 2)
        self.assertEqual(d["FIX_SHAS"], "abc1234")

        # Pass 2 missed without user_granted asks user; with user_granted dispatches fixer
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", "pass2_status=missed")
        self.assertEqual(json.loads(r.stdout)["STATE"], "missed_decision")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", "pass2_status=missed", "--fact", "user_granted=true")
        self.assertEqual(json.loads(r.stdout)["STATE"], "user_granted_fix")

        # gated:BLOCKED_BY_DEFECTS blocks without user_granted, dispatches with comment_then_set when granted
        self._write_pr("OPEN", True, "## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main")
        db = json.loads(r.stdout)
        self.assertEqual(db["STATE"], "blocked_by_defects")
        self.assertEqual(db["PR_STATE"], "gated")
        self.assertEqual(db["PR_GATE"], "BLOCKED_BY_DEFECTS")
        r = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "user_granted_fix")
        self.assertEqual(d["PR_STATE"], "gated")
        self.assertEqual(d["PR_GATE"], "BLOCKED_BY_DEFECTS")
        self.assertEqual(d["PR_UPDATE_MODE"], "comment_then_set")

        # Once user-granted fix is recorded (last pass starts with "Fix"), user_granted advances to Pass 3 verifier & preserves comment_then_set
        state_block_u = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["abc1234","def5678"],"passes":["Pass 1","Fix","Pass 2","Fix 2"],"deferred":[],"gate_changes_kept":[]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)\n\n{state_block_u}", fixes=2)
        ru = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude")
        du = json.loads(ru.stdout)
        self.assertEqual(du["STATE"], "pass2_review")
        self.assertEqual(du["PASS"], 3)
        ruc = self._bs("--json", "next", "--workflow", "loop", "--base", "main", "--fact", "user_granted=true", "--fact", "pass2_status=clean")
        duc = json.loads(ruc.stdout)
        self.assertEqual(duc["STATE"], "finalize_followups")
        self.assertEqual(duc["PR_UPDATE_MODE"], "comment_then_set")

    def test_exec_and_review_next_and_prompts(self) -> None:
        # Add an active plan and commit it on main
        os.makedirs(os.path.join(self.repo, "plans"), exist_ok=True)
        plan_path = os.path.join(self.repo, "plans", "alpha-plan.md")
        with open(plan_path, "w", encoding="utf-8") as f:
            f.write(
                "# Alpha\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n### Phase 1: Core\n- [ ] Task 1.1: build\n"
            )
        self._git("add", "plans/alpha-plan.md")
        self._git("commit", "-q", "-m", "docs: add alpha plan")
        self._git("update-ref", "refs/remotes/origin/main", "HEAD")

        # On main -> exec next says setup_plan_branch
        r = self._bs("--json", "next", "--workflow", "exec")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "setup_plan_branch")
        self.assertEqual(d["PLAN_BRANCH"], "feat/alpha")

        # Simulate checking out feat/alpha
        self._git("checkout", "-q", "-b", "feat/alpha")
        r = self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/alpha-plan.md")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "run_phase_loop")
        self.assertEqual(d["PHASE"], 1)
        self.assertEqual(d["PHASE_NAME"], "Core")
        self.assertEqual(d["PHASE_BRANCH"], "feat/alpha-phase-1")
        self.assertEqual(d["RESUME"], "false")

        # Ready phase PR with auto=true -> auto_merge_phase; without -> awaiting_human_merge
        self._write_pr("OPEN", False, "**Gate:** PASSED")
        r_auto = self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/alpha-plan.md", "--fact", "auto=true")
        self.assertEqual(json.loads(r_auto.stdout)["STATE"], "auto_merge_phase")
        r_man = self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/alpha-plan.md")
        self.assertEqual(json.loads(r_man.stdout)["STATE"], "awaiting_human_merge")

        # Ready phase PR whose CI skipped every check -> ask the user even with auto=true
        self._write_pr("OPEN", False, "**Gate:** PASSED (1 pass; CI: skipped, no check ran)")
        exec_args = ("--json", "next", "--workflow", "exec", "--plan", "plans/alpha-plan.md")
        d_skip = json.loads(self._bs(*exec_args, "--fact", "auto=true").stdout)
        self.assertEqual(d_skip["STATE"], "ask_ci_skipped")
        self.assertEqual(d_skip["ACTION"], "ask_user")
        self.assertEqual(d_skip["PR_CI"], "skipped")
        self.assertIn("ci_skipped_ok=true", d_skip["next"])
        ok_auto = json.loads(self._bs(*exec_args, "--fact", "auto=true", "--fact", "ci_skipped_ok=true").stdout)
        self.assertEqual(ok_auto["STATE"], "auto_merge_phase")
        ok_man = json.loads(self._bs(*exec_args, "--fact", "ci_skipped_ok=true").stdout)
        self.assertEqual(ok_man["STATE"], "awaiting_human_merge")
        stop = json.loads(self._bs(*exec_args, "--fact", "auto=true", "--fact", "ci_skipped_ok=false").stdout)
        self.assertEqual(stop["STATE"], "phase_blocked")
        self.assertIn("user stopped", stop["next"])
        self._clear_pr()

        # Standalone review without delegate -> run_inline; with reachable -> dispatch
        r_rev_inline = self._bs("--json", "next", "--workflow", "review", "--fact", "standalone=true")
        self.assertEqual(json.loads(r_rev_inline.stdout)["ACTION"], "run_inline")
        r_rev_disp = self._bs("--json", "next", "--workflow", "review", "--host", "claude", "--reachable", "claude")
        self.assertEqual(json.loads(r_rev_disp.stdout)["ACTION"], "dispatch")
        # Nothing changed vs base -> last commit is reviewed; DIFF_NOTE survives role routing's own NOTE
        d_rev = json.loads(r_rev_disp.stdout)
        self.assertEqual(d_rev["DIFF_NOTE"], "last-commit")
        self.assertEqual(d_rev["NOTE"], "none")
        self.assertTrue(any("DIFF_NOTE=last-commit" in r for r in d_rev["RULES"]))

        # Prompt rendering for all 5 roles
        findings_file = os.path.join(self.tmp, "findings.md")
        with open(findings_file, "w", encoding="utf-8") as f:
            f.write("- High: bug in parser")

        for args in (
            ("prompt", "implementer", "--branch", "feat/x", "--base", "main", "--task", "Fix parser"),
            ("prompt", "phase-implementer", "--branch", "feat/alpha-phase-1", "--base", "feat/alpha", "--plan", "plans/alpha-plan.md", "--phase", "1"),
            ("prompt", "reviewer", "--base", "main"),
            ("prompt", "fixer", "--branch", "feat/x", "--base", "main", "--findings-file", findings_file),
        ):
            pr = self._bs(*args)
            self.assertEqual(pr.returncode, 0, f"{args}: {pr.stderr}")
            self.assertNotIn("{{BS_", pr.stdout)

        # Verifier prompt pulls FIX_SHAS, DEFERRED, KEPT_GATE from PR state
        state_block = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["deadbee"],"passes":["Pass 1","Fix"],"deferred":["Bug D"],"gate_changes_kept":["eslint: rule"]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status: *Automated AI review & fix cycle in progress...*\n\n{state_block}")
        vp = self._bs("prompt", "verifier", "--branch", "feat/x", "--base", "main", "--pass", "2", "--findings-file", findings_file)
        self.assertEqual(vp.returncode, 0, vp.stderr)
        self.assertIn("deadbee", vp.stdout)
        self.assertIn("Bug D", vp.stdout)
        self.assertIn("eslint: rule", vp.stdout)
        self.assertIn("Code Reviewer (Pass 2)", vp.stdout)
        self.assertIn("`### Resolved`, `### Unresolved`, `### Verification Probes Run`", vp.stdout.strip().splitlines()[-1])

        # Reviewer prompt ends with the required headings, after any leads passed via --extra-file
        leads = os.path.join(self.tmp, "leads.md")
        with open(leads, "w", encoding="utf-8") as f:
            f.write("### Deviations\n- moved guard into helper\n")
        rp = self._bs("prompt", "reviewer", "--base", "main", "--pass", "1", "--extra-file", leads)
        self.assertEqual(rp.returncode, 0, rp.stderr)
        last = rp.stdout.strip().splitlines()[-1]
        self.assertTrue(last.startswith("Reply format"), last)
        for heading in ("High", "Medium", "Low", "Out of Scope", "Verification Probes Run"):
            self.assertIn(f"`### {heading}`", last)
        self.assertLess(rp.stdout.index("moved guard into helper"), rp.stdout.index("Reply format"))

    def test_custom_named_repo_workflow_and_fact_flag(self) -> None:
        hotfix_dir = os.path.join(self.repo, ".bootstrap", "flows", "hotfix")
        os.makedirs(hotfix_dir, exist_ok=True)
        with open(os.path.join(hotfix_dir, "rules.md"), "w", encoding="utf-8") as f:
            f.write(
                "# Hotfix Rules\n\n"
                "Prose outside list items is ignored.\n\n"
                "## workflow\n\n"
                "- Workflow rule for {branch}.\n\n"
                "## wait-approval\n\n"
                "<!-- skipped comment -->\n"
                "- State rule\n"
                "  against {base}.\n"
            )
        hotfix_schema = {
            "schema_version": 1,
            "name": "hotfix",
            "facts": ["git", "pr"],
            "start_state": "gate_check",
            "rules_ref": "rules.md#workflow",
            "emit": {"BRANCH": "{branch}"},
            "emit_optional": {"PR_STATE": "{pr_state}"},
            "states": {
                "gate_check": {
                    "description": "Check custom approval fact",
                    "action": "evaluate",
                    "transitions": [
                        {"trigger": "approved", "target": "ship", "when": {"approved": True}},
                        {"trigger": "need_approval", "target": "wait_approval", "when": {}},
                    ],
                },
                "wait_approval": {
                    "description": "Await approval",
                    "action": "ask_user",
                    "rules_ref": "rules.md#wait-approval",
                    "next": "ask user to approve hotfix on {branch}",
                    "transitions": [{"trigger": "approved", "target": "ship"}],
                },
                "ship": {
                    "description": "Ship hotfix",
                    "action": "stop",
                    "terminal": True,
                    "emit": {"STAGE": "ship"},
                    "next": "ship hotfix on {branch} against {base}",
                },
            },
        }
        with open(os.path.join(hotfix_dir, "workflow.json"), "w", encoding="utf-8") as f:
            json.dump(hotfix_schema, f)

        r1 = self._bs("--json", "next", "--workflow", "hotfix", "--branch", "hotfix/1", "--base", "main")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        self.assertEqual(d1["WORKFLOW"], "hotfix")
        self.assertEqual(d1["STATE"], "wait_approval")
        self.assertEqual(d1["ACTION"], "ask_user")
        self.assertEqual(d1["BRANCH"], "hotfix/1")
        self.assertEqual(d1["PR_STATE"], "none")
        self.assertEqual(d1["RULES"], ["Workflow rule for hotfix/1.", "State rule against main."])

        r1_txt = self._bs("next", "--workflow", "hotfix", "--branch", "hotfix/1", "--base", "main")
        self.assertEqual(r1_txt.returncode, 0, r1_txt.stderr)
        self.assertIn("RULE Workflow rule for hotfix/1.\nRULE State rule against main.\nnext: ", r1_txt.stdout)

        r2 = self._bs("--json", "next", "--workflow", "hotfix", "--branch", "hotfix/1", "--base", "main", "--fact", "approved=true")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["STATE"], "ship")
        self.assertEqual(d2["BRANCH"], "hotfix/1")
        self.assertEqual(d2["STAGE"], "ship")
        self.assertEqual(d2["next"], "ship hotfix on hotfix/1 against main")

        # Repo-local role brief in .bootstrap/roles/role-<name>.md + facts=["none"] + bs prompt --var
        audit_schema = {
            "schema_version": 1,
            "name": "audit",
            "facts": ["none"],
            "start_state": "run_audit",
            "states": {
                "run_audit": {
                    "description": "Dispatch custom repo-local auditor",
                    "action": "dispatch",
                    "role": "auditor",
                    "route_role": "reviewer",
                    "verify": "readonly",
                    "next_cmd": "\"{cli}\" prompt auditor --branch feat/x --base main --var scope=auth",
                    "next": "dispatch custom auditor via NEXT_CMD",
                    "transitions": [{"trigger": "done", "target": "finished"}],
                },
                "finished": {"description": "Done", "action": "stop", "terminal": True, "next": "audit complete"},
            },
        }
        audit_dir = os.path.join(self.repo, ".bootstrap", "flows", "audit")
        os.makedirs(audit_dir, exist_ok=True)
        audit_path = os.path.join(audit_dir, "workflow.json")
        with open(audit_path, "w", encoding="utf-8") as f:
            json.dump(audit_schema, f)

        # Missing repo-local role doc fails schema validation (exit 4)
        bad_audit = self._bs("schema", "--schema", audit_path, "--validate")
        self.assertEqual(bad_audit.returncode, 4)
        self.assertIn("auditor", bad_audit.stderr)

        roles_dir = os.path.join(self.repo, ".bootstrap", "roles")
        os.makedirs(roles_dir, exist_ok=True)
        auditor_doc = os.path.join(roles_dir, "role-auditor.md")
        with open(auditor_doc, "w", encoding="utf-8") as f:
            f.write("# Security Auditor\nCheck auth paths.\n")

        good_audit = self._bs("schema", "--schema", audit_path, "--validate")
        self.assertEqual(good_audit.returncode, 0, good_audit.stderr)

        r_audit = self._bs("--json", "next", "--workflow", "audit", "--host", "claude", "--reachable", "claude")
        self.assertEqual(r_audit.returncode, 0, r_audit.stderr)
        da = json.loads(r_audit.stdout)
        self.assertEqual(da["STATE"], "run_audit")
        self.assertEqual(da["ROLE"], "auditor")
        self.assertEqual(da["VERIFY"], "readonly")

        p_audit = self._bs("prompt", "auditor", "--branch", "feat/x", "--base", "main", "--var", "scope=auth")
        self.assertEqual(p_audit.returncode, 0, p_audit.stderr)
        self.assertIn(auditor_doc, p_audit.stdout)
        self.assertIn("`scope`: `auth`", p_audit.stdout)

        # `bs schema` discovers repo-only workflows and repo overrides in `.bootstrap/flows/`
        s_repo_only = self._bs("schema", "--workflow", "hotfix", "--format", "text")
        self.assertEqual(s_repo_only.returncode, 0, s_repo_only.stderr)
        self.assertIn("workflow: hotfix", s_repo_only.stdout)
        s_all = self._bs("schema", "--format", "text")
        self.assertEqual(s_all.returncode, 0, s_all.stderr)
        self.assertIn("workflow: hotfix", s_all.stdout)

        rev_override = {
            "schema_version": 1,
            "name": "review",
            "facts": ["diff"],
            "start_state": "custom_review",
            "states": {"custom_review": {"description": "Repo override review", "action": "stop", "terminal": True, "next": "custom review"}},
        }
        rev_dir = os.path.join(self.repo, ".bootstrap", "flows", "review")
        os.makedirs(rev_dir, exist_ok=True)
        with open(os.path.join(rev_dir, "workflow.json"), "w", encoding="utf-8") as f:
            json.dump(rev_override, f)
        s_ovr = self._bs("--json", "schema", "--workflow", "review")
        self.assertEqual(s_ovr.returncode, 0, s_ovr.stderr)
        self.assertIn("custom_review", json.loads(s_ovr.stdout)["states"])

    def test_local_loop_lifecycle_never_calls_gh(self) -> None:
        calls_file = os.path.join(self.tmp, "calls")
        if os.path.exists(calls_file):
            os.unlink(calls_file)
        # Starting local-loop on base branch (main) must create a feature/fix branch first
        r0 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main").stdout)
        self.assertEqual(r0["STATE"], "create_branch")

        self._git("checkout", "-q", "-b", "feat/local-only")

        # 0 commits -> implement (writer)
        r1 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(r1["STATE"], "implement")
        self.assertEqual(r1["VERIFY"], "writer")

        # Make commit -> verify_commits (with --role implementer)
        with open(os.path.join(self.repo, "local.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        self._git("add", "local.py")
        self._git("commit", "-q", "-m", "feat: add local module")
        r2 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main").stdout)
        self.assertEqual(r2["STATE"], "verify_commits")
        self.assertEqual(r2["VERIFY_ROLE"], "implementer")
        self.assertIn("--role implementer", r2["NEXT_CMD"])

        # Mark gated -> pass1_review (readonly)
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/local-only").returncode, 0)
        r3 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--host", "claude", "--reachable", "claude,agy", "--pairing").stdout)
        self.assertEqual(r3["STATE"], "pass1_review")
        self.assertEqual(r3["VERIFY"], "readonly")
        self.assertEqual(r3["PROVIDER"], "agy")

        # review_status=needs-fix -> fix_turn (writer)
        r4 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--host", "claude", "--reachable", "claude", "--fact", "review_status=needs-fix").stdout)
        self.assertEqual(r4["STATE"], "fix_turn")
        self.assertEqual(r4["VERIFY"], "writer")

        # Fixer commits -> verify_commits must use --role fixer (even when keeping review_status=needs-fix + fix_used=true)
        with open(os.path.join(self.repo, "local.py"), "w", encoding="utf-8") as f:
            f.write("x = 2\n")
        self._git("add", "local.py")
        self._git("commit", "-q", "-m", "fix: address pass 1 review")
        fix_sha = self._git("rev-parse", "--short", "HEAD")
        r4v = json.loads(
            self._bs(
                "--json",
                "next",
                "--workflow",
                "local-loop",
                "--base",
                "main",
                "--fact",
                "review_status=needs-fix",
                "--fact",
                "fix_used=true",
            ).stdout
        )
        self.assertEqual(r4v["STATE"], "verify_commits")
        self.assertEqual(r4v["VERIFY_ROLE"], "fixer")
        self.assertIn("--role fixer", r4v["NEXT_CMD"])

        # After mark-gated, fix_used=true routes to pass2_review (even if caller still passes review_status=needs-fix)
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/local-only").returncode, 0)
        r5 = json.loads(
            self._bs(
                "--json",
                "next",
                "--workflow",
                "local-loop",
                "--base",
                "main",
                "--host",
                "claude",
                "--reachable",
                "claude",
                "--fact",
                "review_status=needs-fix",
                "--fact",
                "fix_used=true",
                "--fact",
                f"fix_shas={fix_sha}",
            ).stdout
        )
        self.assertEqual(r5["STATE"], "pass2_review")
        self.assertEqual(r5["VERIFY"], "readonly")
        self.assertIn("--no-pr-state", r5["NEXT_CMD"])

        # pass2_status=clean -> done (terminal, no push/PR)
        r6 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--fact", "pass2_status=clean").stdout)
        self.assertEqual(r6["STATE"], "done")
        self.assertEqual(r6["ACTION"], "stop")

        # Second task on the same branch with `--fact since=<head>` starts at implement cleanly
        r7 = json.loads(self._bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--fact", f"since={fix_sha}").stdout)
        self.assertEqual(r7["STATE"], "implement")
        self.assertFalse(os.path.exists(calls_file), f"local-loop unexpectedly invoked gh: {calls_file}")

    def test_pr_body_renders_plan_tasks_gates_and_notes(self) -> None:
        os.makedirs(os.path.join(self.repo, "plans"), exist_ok=True)
        with open(os.path.join(self.repo, "plans", "gamma-plan.md"), "w", encoding="utf-8") as f:
            f.write(
                "# Gamma\n\n**Status:** In Progress\n\n## Implementation Tasks\n\n"
                "### Phase 1: Core\n- [x] Task 1.1: core\n\n"
                "### Phase 2: Polish\n- [x] Task 2.1: polish parser\n  - Test: `t.py`\n"
                "```\n- [ ] Task 9.9: fenced, not a task\n```\n- [ ] Task 2.2: polish docs\n\n"
                "## Risks\n- [ ] Task 3.1: not under Implementation Tasks\n"
            )
        summary = os.path.join(self.tmp, "summary.md")
        with open(summary, "w", encoding="utf-8") as f:
            f.write("Polishes the parser and docs.\n")
        reply = os.path.join(self.tmp, "reply.md")
        with open(reply, "w", encoding="utf-8") as f:
            f.write(
                "Done.\n\n### Deviations\n- Guard moved into a helper.\n\n### Side Sightings\n- maybe a bug\n\n"
                "### Tests Changed\nNone\n\n### Gate Changes\nNone\n\nFull gate: exit 0 @ abc1234 (9s)\n"
            )
        res = self._bs(
            "pr", "body", "--summary-file", summary, "--plan", "plans/gamma-plan.md", "--phase", "2",
            "--implementer-reply", reply, "--gate", "`make lint`: exit 0 (2 s)",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        body = res.stdout
        heads = [ln for ln in body.splitlines() if ln.startswith("## ")]
        self.assertEqual(
            heads,
            ["## Summary", "## Completed Tasks", "## Quality Gates", "## Implementation Notes",
             "## Review Status: *Automated AI review & fix cycle in progress...*"],
        )
        self.assertIn("- [x] Task 2.1: polish parser\n- [ ] Task 2.2: polish docs\n", body)
        for absent in ("Task 1.1", "Task 9.9", "Task 3.1", "Test: `t.py`", "maybe a bug", "### Tests Changed", "### Gate Changes"):
            self.assertNotIn(absent, body)
        self.assertIn("- [x] Full gate: exit 0 @ abc1234 (9s)\n- [x] `make lint`: exit 0 (2 s)\n", body)
        self.assertIn("### Deviations\n\n- Guard moved into a helper.", body)

        # Usage errors end in a next: line
        for bad in (
            ("pr", "body", "--summary-file", summary),
            ("pr", "body", "--summary-file", summary, "--plan", "plans/gamma-plan.md", "--phase", "7"),
            ("pr", "body", "--summary-file", os.path.join(self.tmp, "missing.md"), "--task", "x"),
        ):
            r = self._bs(*bad)
            self.assertEqual(r.returncode, 2, bad)
            self.assertTrue(r.stderr.strip().splitlines()[-1].startswith("next:"), r.stderr)

    def test_branch_create_guardrails(self) -> None:
        self._init_bare_origin()
        for bad in ("main", "invalid", "feat/BadUpper"):
            res = self._bs("branch", "create", bad, "--base", "main")
            self.assertEqual(res.returncode, 2, f"{bad}: {res.stderr}")
            self.assertIn("next:", res.stderr)

        dirty_path = os.path.join(self.repo, "scratch.txt")
        with open(dirty_path, "w", encoding="utf-8") as f:
            f.write("dirty\n")
        dres = self._bs("branch", "create", "feat/clean-branch", "--base", "main")
        self.assertEqual(dres.returncode, 5)
        os.unlink(dirty_path)

        ok = self._bs("--json", "branch", "create", "feat/clean-branch", "--base", "main")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        data = json.loads(ok.stdout)
        self.assertEqual(data["branch"], "feat/clean-branch")
        self.assertEqual(data["from_ref"], "origin/main")
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "HEAD"), "feat/clean-branch")

        dup = self._bs("branch", "create", "feat/clean-branch", "--base", "main")
        self.assertEqual(dup.returncode, 2)
        self.assertIn("already exists locally", dup.stderr)

    def test_loop_end_to_end_pr_fix_and_pass3_replay(self) -> None:
        self._init_bare_origin()

        # Start on main -> create_branch -> run `bs branch create`
        s0 = json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)
        self.assertEqual(s0["STATE"], "create_branch")
        self.assertIn("branch create", s0["NEXT_CMD"])
        bc = self._bs("branch", "create", "feat/e2e-loop", "--base", "main")
        self.assertEqual(bc.returncode, 0, bc.stderr)

        # implement -> commit -> verify_commits (stays blocked until mark-gated)
        s1 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s1["STATE"], "implement")
        pre_sha = self._git("rev-parse", "HEAD")
        with open(os.path.join(self.repo, "feature.py"), "w", encoding="utf-8") as f:
            f.write("def run(): return 1\n")
        self._git("add", "feature.py")
        self._git("commit", "-q", "-m", "feat: add feature")
        imp_sha = self._git("rev-parse", "--short", "HEAD")

        s2 = json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)
        self.assertEqual(s2["STATE"], "verify_commits")
        vc = self._bs(
            "verify", "commits", "--branch", "feat/e2e-loop", "--base", "main", "--role", "implementer",
            "--since", pre_sha, "--gate-line", f"Full gate: exit 0 @ {imp_sha} (2s)",
        )
        self.assertEqual(vc.returncode, 0, vc.stderr)
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)["STATE"], "verify_commits")
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/e2e-loop").returncode, 0)

        # open_draft_pr -> push & stateful `gh pr create --draft` -> pass1_review
        s3 = json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)
        self.assertEqual(s3["STATE"], "open_draft_pr")
        self.assertIn('pr body --summary-file <summary.md> --task "<task>"', s3["NEXT_CMD"])
        self.assertTrue(any("only via" in r and "pr body" in r for r in s3["RULES"]))
        self._git("push", "-q", "-u", "origin", "HEAD")
        summary_md = os.path.join(self.tmp, "summary.md")
        with open(summary_md, "w", encoding="utf-8") as f:
            f.write("Adds the feature.\n")
        body_res = self._bs("pr", "body", "--summary-file", summary_md, "--task", "Add feature", "--gate", "lint: exit 0 (1 s)")
        self.assertEqual(body_res.returncode, 0, body_res.stderr)
        body_md = os.path.join(self.tmp, "body.md")
        with open(body_md, "w", encoding="utf-8") as f:
            f.write(body_res.stdout)
        pr_res = subprocess.run(
            [
                "gh", "pr", "create", "--draft", "--base", "main", "--head", "feat/e2e-loop",
                "--title", "feat: add feature", "--body-file", body_md,
            ],
            cwd=self.repo, env=self.env, text=True, capture_output=True, check=True,
        )
        self.assertIn("pull/1", pr_res.stdout)

        s4 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--host", "claude", "--reachable", "claude,agy", "--pairing").stdout)
        self.assertEqual(s4["STATE"], "pass1_review")
        self.assertEqual(s4["PROVIDER"], "agy")

        # Real `bs review check --pass 1` on a High finding -> needs-fix -> fix_turn
        p1_reply = os.path.join(self.tmp, "pass1.md")
        with open(p1_reply, "w", encoding="utf-8") as f:
            f.write(
                "### High\n- Missing zero check in `feature.py` (`run()`)\n"
                "### Medium\nNone\n### Low\nNone\n### Out of Scope\nNone\n"
                "### Verification Probes Run\n- `python3 -c 'pass'` -> ok\n"
            )
        chk1 = json.loads(self._bs("--json", "review", "check", "--pass", "1", "--base", "origin/main", p1_reply).stdout)
        self.assertEqual(chk1["fields"]["SUMMARY"], "needs-fix")

        s5 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--host", "claude", "--reachable", "claude", "--fact", "triage_status=needs-fix").stdout)
        self.assertEqual(s5["STATE"], "fix_turn")

        # Fixer commits, verifies, pushes, records Fix -> Pass 2
        with open(os.path.join(self.repo, "feature.py"), "w", encoding="utf-8") as f:
            f.write("def run(x=1): return x\n")
        self._git("add", "feature.py")
        self._git("commit", "-q", "-m", "fix: address review feedback")
        fix1 = self._git("rev-parse", "--short", "HEAD")
        self.assertEqual(
            self._bs("verify", "commits", "--branch", "feat/e2e-loop", "--base", "main", "--role", "fixer",
                     "--since", imp_sha, "--gate-line", f"Full gate: exit 0 @ {fix1} (2s)").returncode, 0
        )
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/e2e-loop").returncode, 0)
        self._git("push", "-q", "origin", "HEAD")
        self.assertEqual(self._bs("review", "record", "feat/e2e-loop", "--fix-used", "--fix-sha", fix1, "--pass", "Pass 1", "--pass", "Fix").returncode, 0)

        s6 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s6["STATE"], "pass2_review")
        self.assertEqual(s6["PASS"], 2)
        self.assertEqual(s6["FIX_SHAS"], fix1)

        # Pass 2 unresolved -> bs review set BLOCKED_BY_DEFECTS -> blocked_by_defects
        s7 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--fact", "pass2_status=unresolved").stdout)
        self.assertEqual(s7["STATE"], "finalize_followups")
        self.assertEqual(s7["REVIEW_STATUS"], "BLOCKED_BY_DEFECTS")
        rep1 = os.path.join(self.tmp, "rep1.md")
        with open(rep1, "w", encoding="utf-8") as f:
            f.write("### Findings\n- Unresolved edge case\n")
        self.assertEqual(self._bs("review", "set", "feat/e2e-loop", "BLOCKED_BY_DEFECTS", "2 passes", rep1).returncode, 0)
        with open(os.path.join(self.fake_dir, "pr-feat_e2e-loop.json"), encoding="utf-8") as f:
            pr_body = json.load(f)["body"]
        # The report lands under Review Status; the bs pr body sections stay above it.
        for heading in ("## Summary", "## Completed Tasks", "## Quality Gates", "## Review Status", "### Findings"):
            self.assertIn(heading, pr_body)
        self.assertLess(pr_body.index("## Quality Gates"), pr_body.index("**Gate:** BLOCKED_BY_DEFECTS"))
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)["STATE"], "blocked_by_defects")

        # User grants Fix Turn -> user_granted_fix -> commit + record Fix 2 -> Pass 3 -> clean -> comment_then_set -> wait_ci -> already_ready
        s8 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s8["STATE"], "user_granted_fix")
        self.assertEqual(s8["PR_UPDATE_MODE"], "comment_then_set")

        with open(os.path.join(self.repo, "feature.py"), "w", encoding="utf-8") as f:
            f.write("def run(x=1): return int(x)\n")
        self._git("add", "feature.py")
        self._git("commit", "-q", "-m", "fix: handle non-int")
        fix2 = self._git("rev-parse", "--short", "HEAD")
        self.assertEqual(
            self._bs("verify", "commits", "--branch", "feat/e2e-loop", "--base", "main", "--role", "fixer",
                     "--since", fix1, "--gate-line", f"Full gate: exit 0 @ {fix2} (2s)").returncode, 0
        )
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/e2e-loop").returncode, 0)
        self._git("push", "-q", "origin", "HEAD")
        self.assertEqual(self._bs("review", "record", "feat/e2e-loop", "--fix-sha", fix2, "--pass", "Pass 2", "--pass", "Fix 2").returncode, 0)

        s9 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s9["STATE"], "pass2_review")
        self.assertEqual(s9["PASS"], 3)
        self.assertEqual(s9["FIX_SHAS"], f"{fix1},{fix2}")

        s10 = json.loads(self._bs("--json", "next", "--workflow", "loop", "--fact", "user_granted=true", "--fact", "pass2_status=clean").stdout)
        self.assertEqual(s10["STATE"], "finalize_followups")
        self.assertEqual(s10["REVIEW_STATUS"], "PASSED")
        self.assertEqual(s10["PR_UPDATE_MODE"], "comment_then_set")

        subprocess.run(["gh", "pr", "comment", "feat/e2e-loop", "--body-file", rep1], cwd=self.repo, env=self.env, check=True)
        self.assertEqual(self._bs("review", "set", "feat/e2e-loop", "PASSED", "3 passes").returncode, 0)
        s11 = json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)
        self.assertEqual(s11["STATE"], "wait_ci")
        ci_res = self._bs("--json", "review", "ci", "feat/e2e-loop", "3 passes")
        self.assertEqual(ci_res.returncode, 0, ci_res.stderr)
        self.assertEqual(json.loads(ci_res.stdout)["status"], "PASSED")
        self.assertEqual(json.loads(ci_res.stdout)["ci"], "pass")
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "loop").stdout)["STATE"], "already_ready")
        self.assertTrue(os.path.isfile(os.path.join(self.fake_dir, "comments.log")))

    def test_exec_end_to_end_multi_phase_replay(self) -> None:
        self._init_bare_origin()
        os.makedirs(os.path.join(self.repo, "plans"), exist_ok=True)
        plan_file = os.path.join(self.repo, "plans", "beta-plan.md")
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n### Phase 1: Core\n- [ ] Task 1.1: core\n\n"
                "### Phase 2: Polish\n- [ ] Task 2.1: polish\n"
            )
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: add beta plan")
        self._git("push", "-q", "origin", "main")

        # Main -> setup_plan_branch -> actually run `bs plan branch plans/beta-plan.md`
        e0 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e0["STATE"], "setup_plan_branch")
        pb = self._bs("plan", "branch", "plans/beta-plan.md")
        self.assertEqual(pb.returncode, 0, pb.stderr)
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "HEAD"), "feat/beta")

        # Phase 1 ready to run -> PR states (in-review, fix-used, gated:BLOCKED_BY_DEFECTS, --user-granted, ready)
        e1 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e1["STATE"], "run_phase_loop")
        self.assertEqual(e1["PHASE"], 1)
        self.assertEqual(e1["PHASE_BRANCH"], "feat/beta-phase-1")

        p1_pr = os.path.join(self.fake_dir, "pr-feat_beta-phase-1.json")
        with open(p1_pr, "w", encoding="utf-8") as f:
            json.dump({"state": "OPEN", "isDraft": True, "baseRefName": "feat/beta", "body": "## Review Status: *Automated AI review & fix cycle in progress...*", "commits": []}, f)
        e1_rev = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e1_rev["STATE"], "run_phase_loop")
        self.assertEqual(e1_rev["RESUME"], "true")

        with open(p1_pr, "w", encoding="utf-8") as f:
            json.dump({"state": "OPEN", "isDraft": True, "baseRefName": "feat/beta", "body": "## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)", "commits": []}, f)
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)["STATE"], "phase_blocked")
        e1_gr = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "user_granted=true").stdout)
        self.assertEqual(e1_gr["STATE"], "run_phase_loop")
        self.assertEqual(e1_gr["USER_GRANTED"], "true")

        with open(p1_pr, "w", encoding="utf-8") as f:
            json.dump({"state": "OPEN", "isDraft": False, "baseRefName": "feat/beta", "body": "## Review Status\n\n**Gate:** PASSED (2 passes)", "commits": []}, f)
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)["STATE"], "awaiting_human_merge")
        e1_auto = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "auto=true").stdout)
        self.assertEqual(e1_auto["STATE"], "auto_merge_phase")
        subprocess.run(["gh", "pr", "merge", "feat/beta-phase-1"], cwd=self.repo, env=self.env, check=True)

        # Check off Phase 1 -> Phase 2
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n### Phase 1: Core\n- [x] Task 1.1: core\n\n"
                "### Phase 2: Polish\n- [ ] Task 2.1: polish\n"
            )
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: check phase 1")
        e2 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e2["STATE"], "run_phase_loop")
        self.assertEqual(e2["PHASE"], 2)
        self.assertEqual(e2["PHASE_BRANCH"], "feat/beta-phase-2")

        # Check off Phase 2 -> finalize_plan -> Completed -> plan_closed
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n### Phase 1: Core\n- [x] Task 1.1: core\n\n"
                "### Phase 2: Polish\n- [x] Task 2.1: polish\n"
            )
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: check phase 2")
        e3 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e3["STATE"], "finalize_plan")

        with open(plan_file, "w", encoding="utf-8") as f:
            f.write("# Beta\n\n**Status:** Completed (2026-12-15)\n**Base branch:** main\n")
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: complete beta plan")
        e4 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e4["STATE"], "plan_closed")

        # Final PR open -> final_pr_open (not "already completed"); merged -> plan_closed again
        final_pr = os.path.join(self.fake_dir, "pr-feat_beta.json")
        with open(final_pr, "w", encoding="utf-8") as f:
            json.dump({"state": "OPEN", "isDraft": False, "baseRefName": "main", "body": "Final PR", "commits": []}, f)
        e5 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e5["STATE"], "final_pr_open")
        self.assertEqual(e5["FINAL_PR_STATE"], "ready")
        self.assertNotIn("already", e5["next"])

        # Bare `bs next` (no --plan) on the plan branch finds the Completed plan through `feat/<slug>`,
        # also after a continuous plan moved to plans/archive/.
        e5_bare = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e5_bare["STATE"], "final_pr_open")
        self.assertEqual(e5_bare["PLAN_FILE"], "plans/beta-plan.md")
        os.makedirs(os.path.join(self.repo, "plans", "archive"), exist_ok=True)
        self._git("mv", "plans/beta-plan.md", "plans/archive/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: archive beta plan")
        e5_arch = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e5_arch["STATE"], "final_pr_open")
        self.assertEqual(e5_arch["PLAN_FILE"], "plans/archive/beta-plan.md")

        subprocess.run(["gh", "pr", "merge", "feat/beta"], cwd=self.repo, env=self.env, check=True)
        e6 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/archive/beta-plan.md").stdout)
        self.assertEqual(e6["STATE"], "plan_closed")
        e6_bare = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e6_bare["STATE"], "plan_closed")
        self.assertIn("already completed", e6_bare["next"])

        # Off a plan branch with no active plan, it still says there is nothing to run.
        self._git("checkout", "-q", "-b", "chore/after-beta")
        e7 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e7["STATE"], "plan_closed")
        self.assertIn("no active plan", e7["next"])

    def test_local_loop_no_remote_end_to_end(self) -> None:
        nr_repo = os.path.join(self.tmp, "no-remote")
        os.makedirs(nr_repo)
        subprocess.run(["git", "init", "-q"], cwd=nr_repo, env=self.env, check=True)
        subprocess.run(["git", "branch", "-M", "main"], cwd=nr_repo, env=self.env, check=True)
        with open(os.path.join(nr_repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("v = 0\n")
        subprocess.run(["git", "add", "app.py"], cwd=nr_repo, env=self.env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=nr_repo, env=self.env, check=True)
        calls_file = os.path.join(self.tmp, "nr-calls")
        if os.path.exists(calls_file):
            os.unlink(calls_file)

        def nr_bs(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([BS_BIN, *args], cwd=nr_repo, env=self.env, text=True, capture_output=True)

        # Clear any shared fake-gh calls log before running no-remote flow
        gh_calls = os.path.join(self.fake_dir, "calls")
        if os.path.exists(gh_calls):
            os.unlink(gh_calls)

        n0 = json.loads(nr_bs("--json", "next", "--workflow", "local-loop").stdout)
        self.assertEqual(n0["STATE"], "create_branch")
        self.assertIn("--local", n0["NEXT_CMD"])
        self.assertEqual(nr_bs("branch", "create", "feat/no-remote", "--base", "main", "--local").returncode, 0)

        n1 = json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(n1["STATE"], "implement")
        with open(os.path.join(nr_repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("v = 1\n")
        subprocess.run(["git", "add", "app.py"], cwd=nr_repo, env=self.env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: v1"], cwd=nr_repo, env=self.env, check=True)
        c1 = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=nr_repo, env=self.env, text=True, capture_output=True, check=True).stdout.strip()

        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main").stdout)["STATE"], "verify_commits")
        self.assertEqual(nr_bs("verify", "commits", "--branch", "feat/no-remote", "--base", "main", "--role", "implementer", "--gate-line", f"Full gate: exit 0 @ {c1} (1s)").returncode, 0)
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main").stdout)["STATE"], "verify_commits")
        self.assertEqual(nr_bs("verify", "mark-gated", "--branch", "feat/no-remote").returncode, 0)

        n3 = json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(n3["STATE"], "pass1_review")
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--fact", "pass2_status=clean").stdout)["STATE"], "done")
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local-loop", "--base", "main", "--fact", f"since={c1}").stdout)["STATE"], "implement")
        self.assertFalse(os.path.exists(gh_calls), "no-remote local-loop must never call gh")


if __name__ == "__main__":
    unittest.main()
