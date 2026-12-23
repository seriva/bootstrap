#!/usr/bin/env python3
"""Unit and integration tests for the unified `bs` CLI, workflow schema, state engine, and prompt builder."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI_DIR = os.path.join(REPO_DIR, "cli")
TESTS_DIR = os.path.dirname(os.path.realpath(__file__))
BS_BIN = os.path.join(CLI_DIR, "bs")

for _path in (CLI_DIR, TESTS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from bs_cli import schema  # noqa: E402
from support import BsTestCase, write_fake_gh  # noqa: E402


class SchemaTests(unittest.TestCase):
    def test_validate_schemas_passes_in_repo(self) -> None:
        errors = schema.validate_schemas()
        self.assertEqual(errors, [])

    def test_cli_schema_validate_and_exports(self) -> None:
        res = subprocess.run([BS_BIN, "schema", "--validate"], text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("VALID workflows=exec,local,pr,review", res.stdout)

        jres = subprocess.run([BS_BIN, "schema", "--workflow", "pr", "--format", "json"], text=True, capture_output=True)
        self.assertEqual(jres.returncode, 0, jres.stderr)
        data = json.loads(jres.stdout)
        self.assertEqual(data["name"], "pr")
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

            # Custom modified pr schema proves `bs next` executes JSON transitions directly
            custom_path = os.path.join(td, "custom-pr.json")
            with open(os.path.join(REPO_DIR, "workflows", "flows", "pr", "workflow.json"), "r", encoding="utf-8") as f:
                pr_data = json.load(f)
            pr_data["states"]["custom_gate"] = {
                "description": "Custom schema state",
                "action": "stop",
                "terminal": True,
                "next": "custom schema took over for {branch}",
            }
            pr_data["states"]["preflight"]["transitions"].insert(
                0,
                {
                    "trigger": "custom_override",
                    "target": "custom_gate",
                    "when": {"branch": "feat/custom-hook"},
                },
            )
            with open(custom_path, "w", encoding="utf-8") as f:
                json.dump(pr_data, f)

            bin_dir = os.path.join(td, "bin")
            write_fake_gh(bin_dir, os.path.join(td, "fake-gh"))
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "XDG_STATE_HOME": os.path.join(td, "xdg-state")}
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
                ("missing-sec", "pr", "rules.md#no-such-section"),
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


class WorkflowEngineAndPromptTests(BsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp, self.fake_dir = self.sandbox, self.fake
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self._git("init", "-q")
        self._git("branch", "-M", "main")
        self.commit_file(self.repo, "README.md", "# Test\n", "init")
        self._git("update-ref", "refs/remotes/origin/main", "HEAD")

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

    def test_pr_next_guardrails_and_transitions(self) -> None:
        # Starting pr directly on base branch (main) must create a feature/fix branch first
        r_base = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        self.assertEqual(r_base.returncode, 0, r_base.stderr)
        self.assertEqual(json.loads(r_base.stdout)["STATE"], "create_branch")

        # Retired names point callers to the new names.
        for old, new in (("loop", "pr"), ("local-loop", "local")):
            r_old = self._bs("next", "--workflow", old)
            self.assertEqual(r_old.returncode, 2)
            self.assertIn(f"renamed to '{new}'", r_old.stderr)
            self.assertIn(f"use --workflow {new}", r_old.stderr)

        self._git("checkout", "-q", "-b", "feat/demo")

        # 0 commits ahead -> implement
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--host", "claude", "--reachable", "claude,agy")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "implement")
        self.assertEqual(d["ACTION"], "dispatch")
        self.assertEqual(d["VERIFY"], "writer")
        self.assertEqual(d["ROLE"], "implementer")
        self.assertEqual(d["PROVIDER"], "claude")
        self.assertTrue(any("origin/main" in rule for rule in d["RULES"]))
        self.assertTrue(any("feat/demo" in rule for rule in d["RULES"]))
        r_txt = self._bs("next", "--workflow", "pr", "--base", "main")
        self.assertEqual(r_txt.returncode, 0, r_txt.stderr)
        self.assertIn("RULE Ensure `feat/demo` exists from `origin/main`", r_txt.stdout)

        # Uncommitted edit with 0 commits -> dirty_tree (ask_user)
        with open(os.path.join(self.repo, "dirty.txt"), "w", encoding="utf-8") as f:
            f.write("x\n")
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        d_dirty = json.loads(r.stdout)
        self.assertEqual((d_dirty["STATE"], d_dirty["ACTION"]), ("dirty_tree", "ask_user"))
        os.unlink(os.path.join(self.repo, "dirty.txt"))

        # Make an unverified commit -> must stop at verify_commits, never open_draft_pr
        with open(os.path.join(self.repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        self._git("add", "app.py")
        self._git("commit", "-q", "-m", "feat: add app")
        sha = self._git("rev-parse", "--short", "HEAD")

        # Dirty after commit -> interrupted_worker (ask_user)
        with open(os.path.join(self.repo, "wip.txt"), "w", encoding="utf-8") as f:
            f.write("wip\n")
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        d_int = json.loads(r.stdout)
        self.assertEqual((d_int["STATE"], d_int["ACTION"]), ("interrupted_worker", "ask_user"))
        os.unlink(os.path.join(self.repo, "wip.txt"))

        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")

        # Bad gate line forces full-gate -> still verify_commits until mark-gated
        v = self._bs("verify", "commits", "--branch", "feat/demo", "--base", "main", "--role", "implementer", "--gate-line", "incomplete")
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertIn("GATE=full-gate", v.stdout)
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")

        # Mark gated -> unlocks open_draft_pr
        mg = self._bs("verify", "mark-gated", "--branch", "feat/demo")
        self.assertEqual(mg.returncode, 0, mg.stderr)
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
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
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "verify_commits")
        mg2 = self._bs("verify", "mark-gated", "--branch", "feat/demo")
        self.assertEqual(mg2.returncode, 0, mg2.stderr)
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        self.assertEqual(json.loads(r.stdout)["STATE"], "open_draft_pr")

        # PR in-review without delegate -> pending_review
        ph = "*Automated AI review & fix cycle in progress...*"
        self._write_pr("OPEN", True, f"## Review Status: {ph}")
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--host", "claude")
        self.assertEqual(json.loads(r.stdout)["STATE"], "pending_review")

        # PR in-review with --reviewer agy -> pass1_review routed to agy
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--host", "claude", "--reviewer", "agy", "--reachable", "claude,agy")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "pass1_review")
        self.assertEqual(d["VERIFY"], "readonly")
        self.assertEqual(d["PROVIDER"], "agy")
        self.assertTrue(any("review check --pass 1 <reply.md>" in rule for rule in d["RULES"]))
        self.assertIn("review check --pass 1 <reply.md>", d["next"])

        # Triage outcomes
        for t_status, expected in (("clean", "finalize_followups"), ("needs-fix", "fix_turn"), ("needs-decision", "your_call")):
            r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", f"triage_status={t_status}")
            self.assertEqual(json.loads(r.stdout)["STATE"], expected)
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "triage_status=needs-decision")
        d = json.loads(r.stdout)
        self.assertEqual(d["ACTION"], "ask_user")
        self.assertIn("--accept", d["next"])
        self.assertTrue(any("YOUR_CALL" in rule for rule in d["RULES"]))
        # An unknown triage status never falls through to a fix or a pass.
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "triage_status=docs-only")
        self.assertEqual(json.loads(r.stdout)["STATE"], "pass1_review")

        # fix-used -> pass2_review (never fix_turn)
        state_block = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["abc1234"],"passes":["Pass 1","Fix"],"accepted":["old bug"]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status: {ph}\n\n{state_block}", fixes=1)
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--host", "claude", "--reachable", "claude")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "pass2_review")
        self.assertEqual(d["PASS"], 2)
        self.assertEqual(d["FIX_SHAS"], "abc1234")

        self.assertIn("--accept", d["next"])

        # Pass 2 clean or blocked both finalize; blocked finalizes as BLOCKED_BY_DEFECTS
        for p_status, review_status in (("clean", "PASSED"), ("blocked", "BLOCKED_BY_DEFECTS")):
            r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", f"pass2_status={p_status}")
            d = json.loads(r.stdout)
            self.assertEqual((d["STATE"], d["REVIEW_STATUS"]), ("finalize_followups", review_status))
            self.assertIn("review followups", d["next"])
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "pass2_status=missed")
        self.assertEqual(json.loads(r.stdout)["STATE"], "pass2_review", "old statuses match nothing")

        # gated:BLOCKED_BY_DEFECTS blocks without user_granted, dispatches with comment_then_set when granted
        self._write_pr("OPEN", True, "## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)")
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main")
        db = json.loads(r.stdout)
        self.assertEqual(db["STATE"], "blocked_by_defects")
        self.assertEqual(db["PR_STATE"], "gated")
        self.assertEqual(db["PR_GATE"], "BLOCKED_BY_DEFECTS")
        r = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "user_granted_fix")
        self.assertEqual(d["PR_STATE"], "gated")
        self.assertEqual(d["PR_GATE"], "BLOCKED_BY_DEFECTS")
        self.assertEqual(d["PR_UPDATE_MODE"], "comment_then_set")

        # Once user-granted fix is recorded (last pass starts with "Fix"), user_granted advances to Pass 3 verifier & preserves comment_then_set
        state_block_u = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["abc1234","def5678"],"passes":["Pass 1","Fix","Pass 2","Fix 2"],"accepted":[]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)\n\n{state_block_u}", fixes=2)
        ru = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude")
        du = json.loads(ru.stdout)
        self.assertEqual(du["STATE"], "pass2_review")
        self.assertEqual(du["PASS"], 3)
        ruc = self._bs("--json", "next", "--workflow", "pr", "--base", "main", "--fact", "user_granted=true", "--fact", "pass2_status=clean")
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
        head_full = self._git("rev-parse", "HEAD")
        r = self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/alpha-plan.md")
        d = json.loads(r.stdout)
        self.assertEqual(d["STATE"], "run_task")
        self.assertEqual(d["TASK_ID"], "1.1")
        self.assertEqual(d["TASK_TITLE"], "build")
        self.assertEqual(d["TASK_SINCE"], head_full[:7])
        self.assertEqual(d["RESUME"], "false")
        self.assertIn("--workflow local", d["NEXT_CMD"])
        self.assertIn('--plan "plans/alpha-plan.md"', d["NEXT_CMD"])
        self.assertIn('--task-id "1.1"', d["NEXT_CMD"])
        self.assertIn(f'--since "{head_full}"', d["NEXT_CMD"])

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

        # Prompt rendering for all 4 roles (standalone and plan task)
        findings_file = os.path.join(self.tmp, "findings.md")
        with open(findings_file, "w", encoding="utf-8") as f:
            f.write("- Crash in parser on nil input")

        for args in (
            ("prompt", "implementer", "--branch", "feat/x", "--base", "main", "--task", "Fix parser"),
            ("prompt", "implementer", "--branch", "feat/alpha", "--base", head_full, "--plan", "plans/alpha-plan.md", "--task-id", "1.1"),
            ("prompt", "reviewer", "--base", "main"),
            ("prompt", "fixer", "--branch", "feat/x", "--base", "main", "--findings-file", findings_file),
            ("prompt", "fixer", "--branch", "feat/alpha", "--base", head_full, "--plan", "plans/alpha-plan.md", "--task-id", "1.1", "--findings-file", findings_file),
        ):
            pr = self._bs(*args)
            self.assertEqual(pr.returncode, 0, f"{args}: {pr.stderr}")
            self.assertNotIn("{{BS_", pr.stdout)
        plan_prompt = self._bs("prompt", "implementer", "--branch", "feat/alpha", "--base", head_full, "--plan", "plans/alpha-plan.md", "--task-id", "1.1")
        self.assertIn("`PLAN_FILE`: `plans/alpha-plan.md`", plan_prompt.stdout)
        self.assertIn("Task 1.1: build of plans/alpha-plan.md", plan_prompt.stdout)
        self.assertIn(f"`BASE`: `{head_full}`", plan_prompt.stdout)

        # Verifier prompt pulls FIX_SHAS and the accepted items (legacy deferred/gate_changes_kept included) from PR state
        state_block = '<!-- bs-review-state:v1\n{"fix_used":true,"fix_shas":["deadbee"],"passes":["Pass 1","Fix"],"accepted":["Bug D"],"gate_changes_kept":["eslint: rule"]}\n-->'
        self._write_pr("OPEN", True, f"## Review Status: *Automated AI review & fix cycle in progress...*\n\n{state_block}")
        vp = self._bs("prompt", "verifier", "--branch", "feat/x", "--base", "main", "--pass", "2", "--findings-file", findings_file)
        self.assertEqual(vp.returncode, 0, vp.stderr)
        self.assertIn("deadbee", vp.stdout)
        self.assertIn("Bug D", vp.stdout)
        self.assertIn("eslint: rule", vp.stdout)
        self.assertIn("Code Reviewer (Pass 2)", vp.stdout)
        self.assertIn("Accepted by the user (never Blocking): Bug D; eslint: rule", vp.stdout)
        self.assertIn("`### Resolved`, `### Blocking`, `### Probes`", vp.stdout.strip().splitlines()[-1])

        # Reviewer prompt ends with the required headings, after any leads passed via --extra-file
        leads = os.path.join(self.tmp, "leads.md")
        with open(leads, "w", encoding="utf-8") as f:
            f.write("### Deviations\n- moved guard into helper\n")
        rp = self._bs("prompt", "reviewer", "--base", "main", "--pass", "1", "--extra-file", leads)
        self.assertEqual(rp.returncode, 0, rp.stderr)
        last = rp.stdout.strip().splitlines()[-1]
        self.assertTrue(last.startswith("Reply format"), last)
        for heading in ("Blocking", "Follow-up", "Nit", "Probes"):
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

    def test_local_lifecycle_never_calls_gh(self) -> None:
        calls_file = os.path.join(self.fake_dir, "calls")
        # Starting local on base branch (main) must create a feature/fix branch first
        r0 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main").stdout)
        self.assertEqual(r0["STATE"], "create_branch")

        self._git("checkout", "-q", "-b", "feat/local-only")

        # 0 commits -> implement (writer)
        r1 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(r1["STATE"], "implement")
        self.assertEqual(r1["VERIFY"], "writer")

        # Make commit -> verify_commits (with --role implementer)
        with open(os.path.join(self.repo, "local.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        self._git("add", "local.py")
        self._git("commit", "-q", "-m", "feat: add local module")
        r2 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main").stdout)
        self.assertEqual(r2["STATE"], "verify_commits")
        self.assertEqual(r2["VERIFY_ROLE"], "implementer")
        self.assertIn("--role implementer", r2["NEXT_CMD"])

        # Mark gated -> pass1_review (readonly)
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/local-only").returncode, 0)
        r3 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude,agy", "--reviewer", "agy").stdout)
        self.assertEqual(r3["STATE"], "pass1_review")
        self.assertEqual(r3["VERIFY"], "readonly")
        self.assertEqual(r3["PROVIDER"], "agy")

        # review_status=needs-decision -> your_call (ask_user, never re-dispatches pass1_review)
        r3b = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude", "--fact", "review_status=needs-decision").stdout)
        self.assertEqual((r3b["STATE"], r3b["ACTION"]), ("your_call", "ask_user"))
        self.assertIn("--accept", r3b["next"])
        self.assertTrue(any("YOUR_CALL" in rule for rule in r3b["RULES"]))

        # review_status=needs-fix -> fix_turn (writer)
        r4 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude", "--fact", "review_status=needs-fix").stdout)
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
                "local",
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
                "local",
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
        r6 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--fact", "pass2_status=clean").stdout)
        self.assertEqual(r6["STATE"], "done")
        self.assertEqual(r6["ACTION"], "stop")

        # Second task on the same branch with `--fact since=<head>` starts at implement cleanly
        r7 = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", "--fact", f"since={fix_sha}").stdout)
        self.assertEqual(r7["STATE"], "implement")
        self.assertFalse(os.path.exists(calls_file), f"local workflow unexpectedly invoked gh: {calls_file}")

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
            "pr", "body", "--summary-file", summary, "--plan", "plans/gamma-plan.md",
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
        self.assertIn("- [x] Task 1.1: core\n- [x] Task 2.1: polish parser\n- [ ] Task 2.2: polish docs\n", body)
        for absent in ("Task 9.9", "Task 3.1", "Test: `t.py`", "maybe a bug", "### Tests Changed", "### Gate Changes"):
            self.assertNotIn(absent, body)
        self.assertIn("- [x] Full gate: exit 0 @ abc1234 (9s)\n- [x] `make lint`: exit 0 (2 s)\n", body)
        self.assertIn("### Deviations\n\n- Guard moved into a helper.", body)

        # --final omits the draft Review Status placeholder and still finds continuous plans moved to plans/archive/.
        os.makedirs(os.path.join(self.repo, "plans", "archive"), exist_ok=True)
        os.replace(
            os.path.join(self.repo, "plans", "gamma-plan.md"),
            os.path.join(self.repo, "plans", "archive", "gamma-plan.md"),
        )
        fres = self._bs(
            "pr", "body", "--final", "--summary-file", summary, "--plan", "plans/gamma-plan.md",
            "--gate", "`make test`: exit 0 (5 s)",
        )
        self.assertEqual(fres.returncode, 0, fres.stderr)
        fheads = [ln for ln in fres.stdout.splitlines() if ln.startswith("## ")]
        self.assertEqual(fheads, ["## Summary", "## Completed Tasks", "## Quality Gates"])
        self.assertNotIn("Review Status", fres.stdout)
        self.assertIn("- [x] Task 2.1: polish parser", fres.stdout)
        self.assertIn("- [x] `make test`: exit 0 (5 s)", fres.stdout)

        # Usage errors end in a next: line
        empty_plan = os.path.join(self.repo, "plans", "empty-plan.md")
        with open(empty_plan, "w", encoding="utf-8") as f:
            f.write("# Empty\n\n**Status:** Draft\n\n## Implementation Tasks\n")
        for bad in (
            ("pr", "body", "--summary-file", summary),
            ("pr", "body", "--summary-file", summary, "--plan", "plans/empty-plan.md"),
            ("pr", "body", "--summary-file", os.path.join(self.tmp, "missing.md"), "--task", "x"),
        ):
            r = self._bs(*bad)
            self.assertEqual(r.returncode, 2, bad)
            self.assertTrue(r.stderr.strip().splitlines()[-1].startswith("next:"), r.stderr)

    def test_branch_create_guardrails(self) -> None:
        bare = self._init_bare_origin()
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

        # Deleting a remote base branch on origin must be noticed (pruned) rather than using a stale ref.
        self._git("push", "-q", "origin", "main:feat/deleted-base")
        self._git("fetch", "-q", "origin")
        subprocess.run(
            ["git", "update-ref", "-d", "refs/heads/feat/deleted-base"],
            cwd=bare,
            check=True,
            capture_output=True,
        )
        stale = self._bs("branch", "create", "feat/from-deleted", "--base", "feat/deleted-base")
        self.assertEqual(stale.returncode, 2)
        self.assertIn("origin/feat/deleted-base not found", stale.stderr)

    def test_pr_end_to_end_fix_and_pass3_replay(self) -> None:
        self._init_bare_origin()

        # Start on main -> create_branch -> run `bs branch create`
        s0 = json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)
        self.assertEqual(s0["STATE"], "create_branch")
        self.assertIn("branch create", s0["NEXT_CMD"])
        bc = self._bs("branch", "create", "feat/e2e-loop", "--base", "main")
        self.assertEqual(bc.returncode, 0, bc.stderr)

        # implement -> commit -> verify_commits (stays blocked until mark-gated)
        s1 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s1["STATE"], "implement")
        pre_sha = self._git("rev-parse", "HEAD")
        with open(os.path.join(self.repo, "feature.py"), "w", encoding="utf-8") as f:
            f.write("def run(): return 1\n")
        self._git("add", "feature.py")
        self._git("commit", "-q", "-m", "feat: add feature")
        imp_sha = self._git("rev-parse", "--short", "HEAD")

        s2 = json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)
        self.assertEqual(s2["STATE"], "verify_commits")
        vc = self._bs(
            "verify", "commits", "--branch", "feat/e2e-loop", "--base", "main", "--role", "implementer",
            "--since", pre_sha, "--gate-line", f"Full gate: exit 0 @ {imp_sha} (2s)",
        )
        self.assertEqual(vc.returncode, 0, vc.stderr)
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)["STATE"], "verify_commits")
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/e2e-loop").returncode, 0)

        # open_draft_pr -> push & stateful `gh pr create --draft` -> pass1_review
        s3 = json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)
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

        s4 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--host", "claude", "--reachable", "claude,agy", "--reviewer", "agy").stdout)
        self.assertEqual(s4["STATE"], "pass1_review")
        self.assertEqual(s4["PROVIDER"], "agy")

        # Real `bs review check --pass 1`: a your-call item -> your_call; the user accepts it -> needs-fix -> fix_turn
        p1_reply = os.path.join(self.tmp, "pass1.md")
        with open(p1_reply, "w", encoding="utf-8") as f:
            f.write(
                "### Blocking\n- Missing zero check in `feature.py` (`run()`)\n"
                '- `run()` returns 1 where the task says 0 (your call: plan design: "return 0")\n'
                "### Follow-up\n- Old helper `base.txt` loader ignores encoding\n### Nit\nNone\n"
                "### Probes\n- `python3 -c 'pass'` -> ok\n"
            )
        chk1 = json.loads(self._bs("--json", "review", "check", "--pass", "1", p1_reply).stdout)
        self.assertEqual((chk1["fields"]["SUMMARY"], chk1["fields"]["YOUR_CALL"]), ("needs-decision", 1))
        s4b = json.loads(self._bs("--json", "next", "--workflow", "pr", "--fact", "triage_status=needs-decision").stdout)
        self.assertEqual((s4b["STATE"], s4b["ACTION"]), ("your_call", "ask_user"))
        accepted = "`run()` returns 1 where the task says 0"
        self.assertEqual(self._bs("review", "record", "feat/e2e-loop", "--accept", accepted).returncode, 0)
        chk1 = json.loads(self._bs("--json", "review", "check", "--pass", "1", "--accept", accepted, p1_reply).stdout)
        self.assertEqual((chk1["fields"]["SUMMARY"], chk1["blocking"]), ("needs-fix", ["Missing zero check in `feature.py` (`run()`)"]))

        s5 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--host", "claude", "--reachable", "claude", "--fact", "triage_status=needs-fix").stdout)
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

        s6 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s6["STATE"], "pass2_review")
        self.assertEqual(s6["PASS"], 2)
        self.assertEqual(s6["FIX_SHAS"], fix1)

        # Pass 2 still blocked -> bs review set BLOCKED_BY_DEFECTS -> blocked_by_defects
        p2_reply = os.path.join(self.tmp, "pass2.md")
        with open(p2_reply, "w", encoding="utf-8") as f:
            f.write("### Resolved\n- Zero check added\n### Blocking\n- Non-int input still crashes\n### Probes\n- `run('a')` -> TypeError\n")
        accepted_now = self._bs("review", "get", "feat/e2e-loop").stdout
        self.assertIn(f"ACCEPTED {accepted}", accepted_now)
        chk2 = json.loads(self._bs("--json", "review", "check", "--pass", "2", "--accept", accepted, p2_reply).stdout)
        self.assertEqual(chk2["fields"]["SUMMARY"], "blocked")
        s7 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--fact", "pass2_status=blocked").stdout)
        self.assertEqual(s7["STATE"], "finalize_followups")
        self.assertEqual(s7["REVIEW_STATUS"], "BLOCKED_BY_DEFECTS")
        rep1 = os.path.join(self.tmp, "rep1.md")
        with open(rep1, "w", encoding="utf-8") as f:
            f.write("### Findings\n- Blocking: non-int input still crashes\n")
        self.assertEqual(self._bs("review", "set", "feat/e2e-loop", "BLOCKED_BY_DEFECTS", "2 passes", rep1).returncode, 0)
        with open(os.path.join(self.fake_dir, "pr-feat_e2e-loop.json"), encoding="utf-8") as f:
            pr_body = json.load(f)["body"]
        # The report lands under Review Status; the bs pr body sections stay above it.
        for heading in ("## Summary", "## Completed Tasks", "## Quality Gates", "## Review Status", "### Findings"):
            self.assertIn(heading, pr_body)
        self.assertLess(pr_body.index("## Quality Gates"), pr_body.index("**Gate:** BLOCKED_BY_DEFECTS"))
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)["STATE"], "blocked_by_defects")

        # User grants Fix Turn -> user_granted_fix -> commit + record Fix 2 -> Pass 3 -> clean -> comment_then_set -> wait_ci -> already_ready
        s8 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude").stdout)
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

        s9 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--fact", "user_granted=true", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(s9["STATE"], "pass2_review")
        self.assertEqual(s9["PASS"], 3)
        self.assertEqual(s9["FIX_SHAS"], f"{fix1},{fix2}")

        s10 = json.loads(self._bs("--json", "next", "--workflow", "pr", "--fact", "user_granted=true", "--fact", "pass2_status=clean").stdout)
        self.assertEqual(s10["STATE"], "finalize_followups")
        self.assertEqual(s10["REVIEW_STATUS"], "PASSED")
        self.assertEqual(s10["PR_UPDATE_MODE"], "comment_then_set")

        # Finalize records the pass-1 follow-up once, with the branch as provenance
        fu = self._bs("review", "followups", "feat/e2e-loop", p1_reply, p2_reply)
        self.assertEqual(fu.returncode, 0, fu.stderr)
        self.assertIn("FOLLOW_UPS_ADDED=1", fu.stdout)
        with open(os.path.join(self.repo, "plans", "follow-ups.md"), encoding="utf-8") as f:
            self.assertIn("- Old helper `base.txt` loader ignores encoding (feat/e2e-loop)", f.read())
        self._git("add", "plans/follow-ups.md")
        self._git("commit", "-q", "-m", "docs(review): record review follow-ups")
        self._git("push", "-q", "origin", "HEAD")

        subprocess.run(["gh", "pr", "comment", "feat/e2e-loop", "--body-file", rep1], cwd=self.repo, env=self.env, check=True)
        self.assertEqual(self._bs("review", "set", "feat/e2e-loop", "PASSED", "3 passes").returncode, 0)
        s11 = json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)
        self.assertEqual(s11["STATE"], "wait_ci")
        ci_res = self._bs("--json", "review", "ci", "feat/e2e-loop", "3 passes")
        self.assertEqual(ci_res.returncode, 0, ci_res.stderr)
        self.assertEqual(json.loads(ci_res.stdout)["status"], "PASSED")
        self.assertEqual(json.loads(ci_res.stdout)["ci"], "pass")
        self.assertEqual(json.loads(self._bs("--json", "next", "--workflow", "pr").stdout)["STATE"], "already_ready")
        self.assertTrue(os.path.isfile(os.path.join(self.fake_dir, "comments.log")))

    def test_exec_end_to_end_flat_tasks_replay(self) -> None:
        self._init_bare_origin()
        os.makedirs(os.path.join(self.repo, "plans"), exist_ok=True)
        plan_file = os.path.join(self.repo, "plans", "beta-plan.md")
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [ ] Task 1: core\n- [ ] Task 2: polish\n"
            )
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "docs: add beta plan")
        self._git("push", "-q", "origin", "main")

        gh_calls = os.path.join(self.fake_dir, "calls")
        if os.path.exists(gh_calls):
            os.unlink(gh_calls)

        # Main -> setup_plan_branch -> run `bs plan branch plans/beta-plan.md`
        e0 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e0["STATE"], "setup_plan_branch")
        pb = self._bs("plan", "branch", "plans/beta-plan.md")
        self.assertEqual(pb.returncode, 0, pb.stderr)
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "HEAD"), "feat/beta")

        # Task 1 ready to run via local on feat/beta (no gh calls)
        since1 = self._git("rev-parse", "HEAD")
        e1 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e1["STATE"], "run_task")
        self.assertEqual(e1["RESUME"], "false")
        self.assertEqual(e1["TASK_ID"], "1")
        self.assertEqual(e1["TASK_TITLE"], "core")
        self.assertIn(f'--since "{since1}"', e1["NEXT_CMD"])

        # An unmerged legacy phase branch blocks exec instead of being silently abandoned.
        self._git("checkout", "-q", "-b", "feat/beta-phase-1")
        self.commit_file(self.repo, "legacy.py", "legacy = 1\n", "feat: legacy phase work")
        self._git("checkout", "-q", "feat/beta")
        e_legacy = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e_legacy["STATE"], "plan_blocked")
        self.assertIn("feat/beta-phase-1", e_legacy["next"])
        self._git("branch", "-D", "feat/beta-phase-1")

        # Drive local for Task 1: implement -> commit + check off
        ll_base_args = (
            "--json", "next", "--workflow", "local", "--branch", "feat/beta", "--base", "main",
            "--plan", "plans/beta-plan.md", "--task-id", "1", "--since", since1,
            "--host", "claude", "--reachable", "claude",
        )
        t1_imp = json.loads(self._bs(*ll_base_args).stdout)
        self.assertEqual(t1_imp["STATE"], "implement")
        self.assertEqual(t1_imp["DIFF_BASE"], since1)
        self.assertIn(f'--base "{since1}"', t1_imp["NEXT_CMD"])
        self.assertIn('--plan "plans/beta-plan.md" --task-id "1"', t1_imp["NEXT_CMD"])

        with open(os.path.join(self.repo, "core.py"), "w", encoding="utf-8") as f:
            f.write("core = 1\n")
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1: core\n- [ ] Task 2: polish\n"
            )
        self._git("add", "core.py", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "feat(beta): core (Task 1)")

        # Re-running exec before Task 1's review finishes must resume Task 1 (never skip to Task 2).
        e1_unrev = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e1_unrev["STATE"], "run_task")
        self.assertEqual(e1_unrev["RESUME"], "true")
        self.assertEqual(e1_unrev["TASK_ID"], "1")
        self.assertIn(f'--since "{since1}"', e1_unrev["NEXT_CMD"])

        # Marking Task 1 blocked halts exec on plan_blocked until a new fix commit lands.
        self.assertEqual(self._bs("verify", "mark-blocked", "--branch", "feat/beta").returncode, 0)
        e1_blk = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e1_blk["STATE"], "plan_blocked")
        self.assertIn("BLOCKED_BY_DEFECTS", e1_blk["next"])

        # Fixing Task 1 unblocks exec into resuming review from since1.
        self.commit_file(self.repo, "core.py", "core = 2\n", "fix(beta): address review feedback")
        c1_fix = self._git("rev-parse", "--short", "HEAD")
        e1_res = json.loads(self._bs("--json", "next", "--workflow", "exec", "--plan", "plans/beta-plan.md").stdout)
        self.assertEqual(e1_res["STATE"], "run_task")
        self.assertEqual(e1_res["RESUME"], "true")
        self.assertEqual(e1_res["TASK_ID"], "1")
        self.assertIn(f'--since "{since1}"', e1_res["NEXT_CMD"])

        t1_ver = json.loads(self._bs(*ll_base_args).stdout)
        self.assertEqual(t1_ver["STATE"], "verify_commits")
        self.assertIn('--plan "plans/beta-plan.md"', t1_ver["NEXT_CMD"])
        vc1 = self._bs(
            "verify", "commits", "--branch", "feat/beta", "--base", since1, "--role", "implementer",
            "--plan", "plans/beta-plan.md", "--since", since1, "--gate-line", f"Task gate: exit 0 @ {c1_fix} (3s)",
        )
        self.assertEqual(vc1.returncode, 0, vc1.stderr)
        self.assertIn("GATE=lint-and-tests", vc1.stdout)
        self.assertIn("REASON=task-gate-verified", vc1.stdout)
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/beta").returncode, 0)

        t1_rev = json.loads(self._bs(*ll_base_args).stdout)
        self.assertEqual(t1_rev["STATE"], "pass1_review")
        self.assertIn(f"git diff {since1}...HEAD", t1_rev["NEXT_CMD"])
        t1_done = json.loads(self._bs(*ll_base_args, "--fact", "review_status=clean").stdout)
        self.assertEqual(t1_done["STATE"], "done")
        self.assertIn("verify mark-reviewed", t1_done["next"])
        self.assertEqual(self._bs("verify", "mark-reviewed", "--branch", "feat/beta").returncode, 0)

        # Back in exec -> Task 2 with new --since pointing at Task 1's reviewed HEAD, still zero gh calls
        since2 = self._git("rev-parse", "HEAD")
        e2 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e2["STATE"], "run_task")
        self.assertEqual(e2["RESUME"], "false")
        self.assertEqual(e2["TASK_ID"], "2")
        self.assertIn(f'--since "{since2}"', e2["NEXT_CMD"])
        t2_imp = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/beta", "--base", "main",
                "--plan", "plans/beta-plan.md", "--task-id", "2", "--since", since2,
                "--host", "claude", "--reachable", "claude",
            ).stdout
        )
        self.assertEqual(t2_imp["STATE"], "implement")
        self.assertFalse(os.path.exists(gh_calls), "exec task run must not invoke gh")

        # Check off Task 2 (final task) -> exec must resume review before allowing finalize_plan
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Beta\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1: core\n- [x] Task 2: polish\n"
            )
        self._git("add", "plans/beta-plan.md")
        self._git("commit", "-q", "-m", "feat(beta): polish (Task 2)")
        e2_unrev = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e2_unrev["STATE"], "run_task")
        self.assertEqual(e2_unrev["RESUME"], "true")
        self.assertEqual(e2_unrev["TASK_ID"], "2")
        self.assertIn(f'--since "{since2}"', e2_unrev["NEXT_CMD"])

        # After mark-reviewed on Task 2 -> finalize_plan
        self.assertEqual(self._bs("verify", "mark-reviewed", "--branch", "feat/beta").returncode, 0)
        e3 = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e3["STATE"], "finalize_plan")
        self.assertIn('pr body --final --summary-file <summary.md> --plan "plans/beta-plan.md"', e3["NEXT_CMD"])

        # Merging origin/main during finalize_plan must stay in finalize_plan (never send main's changes into task review).
        self._git("checkout", "-q", "main")
        self.commit_file(self.repo, "main_update.py", "m = 1\n", "feat: upstream main change")
        self._git("push", "-q", "origin", "main")
        self._git("checkout", "-q", "feat/beta")
        self._git("merge", "-q", "--no-edit", "origin/main")
        e3_merged = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e3_merged["STATE"], "finalize_plan")

        # Merging a non-base branch still counts as unreviewed.
        pre_side = self._git("rev-parse", "HEAD")
        self._git("checkout", "-q", "-b", "feat/side-work", "origin/main")
        self.commit_file(self.repo, "side.py", "s = 1\n", "feat: unrelated branch")
        self._git("checkout", "-q", "feat/beta")
        self._git("merge", "-q", "--no-edit", "feat/side-work")
        e3_side = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e3_side["STATE"], "run_task")
        self.assertEqual(e3_side["RESUME"], "true")
        self.assertIn(f'--since "{pre_side}"', e3_side["NEXT_CMD"])
        self._git("reset", "-q", "--hard", pre_side)
        self._git("branch", "-D", "feat/side-work")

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

    def test_local_no_remote_end_to_end(self) -> None:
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

        n0 = json.loads(nr_bs("--json", "next", "--workflow", "local").stdout)
        self.assertEqual(n0["STATE"], "create_branch")
        self.assertIn("--local", n0["NEXT_CMD"])
        self.assertEqual(nr_bs("branch", "create", "feat/no-remote", "--base", "main", "--local").returncode, 0)

        n1 = json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(n1["STATE"], "implement")
        with open(os.path.join(nr_repo, "app.py"), "w", encoding="utf-8") as f:
            f.write("v = 1\n")
        subprocess.run(["git", "add", "app.py"], cwd=nr_repo, env=self.env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: v1"], cwd=nr_repo, env=self.env, check=True)
        c1 = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=nr_repo, env=self.env, text=True, capture_output=True, check=True).stdout.strip()

        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main").stdout)["STATE"], "verify_commits")
        self.assertEqual(nr_bs("verify", "commits", "--branch", "feat/no-remote", "--base", "main", "--role", "implementer", "--gate-line", f"Full gate: exit 0 @ {c1} (1s)").returncode, 0)
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main").stdout)["STATE"], "verify_commits")
        self.assertEqual(nr_bs("verify", "mark-gated", "--branch", "feat/no-remote").returncode, 0)

        n3 = json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main", "--host", "claude", "--reachable", "claude").stdout)
        self.assertEqual(n3["STATE"], "pass1_review")
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main", "--fact", "pass2_status=clean").stdout)["STATE"], "done")
        self.assertEqual(json.loads(nr_bs("--json", "next", "--workflow", "local", "--base", "main", "--fact", f"since={c1}").stdout)["STATE"], "implement")
        self.assertFalse(os.path.exists(gh_calls), "no-remote local workflow must never call gh")

    def test_resume_wip_takeover_in_exec_local_pr_and_prompts(self) -> None:
        self._init_bare_origin()
        os.makedirs(os.path.join(self.repo, "plans"), exist_ok=True)
        plan_rel = "plans/wip-plan.md"
        plan_file = os.path.join(self.repo, plan_rel)
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# WIP\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [ ] Task 1: first\n- [ ] Task 2: second\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "docs: add wip plan")
        self._git("push", "-q", "origin", "main")

        # Prompts: --resume-wip authorizes writers only and is rejected for read-only roles.
        findings = os.path.join(self.tmp, "wip-findings.md")
        with open(findings, "w", encoding="utf-8") as f:
            f.write("- Fix crash\n")
        p_imp = self._bs("prompt", "implementer", "--branch", "feat/wip", "--base", "main", "--task", "Finish WIP", "--resume-wip")
        self.assertEqual(p_imp.returncode, 0, p_imp.stderr)
        self.assertIn("`WIP_TAKEOVER`: `true`", p_imp.stdout)
        p_fix = self._bs("prompt", "fixer", "--branch", "feat/wip", "--base", "main", "--findings-file", findings, "--resume-wip")
        self.assertEqual(p_fix.returncode, 0, p_fix.stderr)
        self.assertIn("`WIP_TAKEOVER`: `true`", p_fix.stdout)
        for ro_args in (
            ("prompt", "reviewer", "--base", "main", "--resume-wip"),
            ("prompt", "verifier", "--branch", "feat/wip", "--base", "main", "--no-pr-state", "--resume-wip"),
        ):
            r_ro = self._bs(*ro_args)
            self.assertEqual(r_ro.returncode, 2, ro_args)
            self.assertIn("next:", r_ro.stderr)

        # Invalid --fact resume_wip values fail fast with exit 2 and next:
        bad_rw = self._bs("next", "--workflow", "local", "--base", "main", "--fact", "resume_wip=bogus")
        self.assertEqual(bad_rw.returncode, 2)
        self.assertIn("next:", bad_rw.stderr)

        # Dirty tree while still on base branch stops immediately (never prompts with impossible keep-WIP choices) and never calls gh.
        gh_calls = os.path.join(self.fake_dir, "calls")
        if os.path.exists(gh_calls):
            os.unlink(gh_calls)
        wip_file = os.path.join(self.repo, "wip.py")
        with open(wip_file, "w", encoding="utf-8") as f:
            f.write("wip = 1\n")
        for extra in ((), ("--fact", "resume_wip=true")):
            e_base = json.loads(self._bs("--json", "next", "--workflow", "exec", *extra).stdout)
            self.assertEqual((e_base["STATE"], e_base["ACTION"]), ("plan_blocked", "stop"), extra)
            l_base = json.loads(self._bs("--json", "next", "--workflow", "local", "--base", "main", *extra).stdout)
            self.assertEqual((l_base["STATE"], l_base["ACTION"]), ("dirty_unresumable", "stop"), extra)
            self.assertNotIn("--fact resume_wip=true", l_base["next"])
            p_base = json.loads(self._bs("--json", "next", "--workflow", "pr", "--base", "main", *extra).stdout)
            self.assertEqual((p_base["STATE"], p_base["ACTION"]), ("dirty_unresumable", "stop"), extra)
            self.assertNotIn("--fact resume_wip=true", p_base["next"])
        self.assertFalse(os.path.exists(gh_calls), "pr on dirty base branch must not invoke gh")
        os.unlink(wip_file)

        # Create plan branch and finish Task 1 cleanly.
        self.assertEqual(self._bs("plan", "branch", plan_rel).returncode, 0)
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# WIP\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1: first\n- [ ] Task 2: second\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "feat(wip): first (Task 1)")
        self.assertEqual(self._bs("verify", "mark-reviewed", "--branch", "feat/wip").returncode, 0)
        since2 = self._git("rev-parse", "HEAD")

        # Interrupted worker leaves dirty Task 2 WIP on feat/wip (0 commits since Task 1).
        with open(wip_file, "w", encoding="utf-8") as f:
            f.write("task2 = 1\n")
        e_blk = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual((e_blk["STATE"], e_blk["ACTION"]), ("dirty_tree", "ask_user"))
        self.assertIn("--fact resume_wip=true", e_blk["next"])

        l_dirty = json.loads(
            self._bs("--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main", "--since", since2).stdout
        )
        self.assertEqual((l_dirty["STATE"], l_dirty["ACTION"]), ("dirty_tree", "ask_user"))
        l_int = json.loads(
            self._bs("--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main").stdout
        )
        self.assertEqual((l_int["STATE"], l_int["ACTION"]), ("interrupted_worker", "ask_user"))

        e_wip = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "resume_wip=true").stdout)
        self.assertEqual(e_wip["STATE"], "run_task")
        self.assertEqual(e_wip["RESUME"], "true")
        self.assertEqual(e_wip["TASK_ID"], "2")
        self.assertIn(f'--since "{since2}" --fact resume_wip=true', e_wip["NEXT_CMD"])

        # exec forwards explicit role values (e.g. resume_wip=fixer) into local's NEXT_CMD.
        e_wip_fix = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "resume_wip=fixer").stdout)
        self.assertEqual(e_wip_fix["STATE"], "run_task")
        self.assertIn(f'--since "{since2}" --fact resume_wip=fixer', e_wip_fix["NEXT_CMD"])

        # Interrupted worker checked off the final task in the working tree without committing -> still run_task, not finalize_plan.
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# WIP\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1: first\n- [x] Task 2: second\n"
            )
        e_fin_wip = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "resume_wip=true").stdout)
        self.assertEqual(e_fin_wip["STATE"], "run_task")
        self.assertEqual(e_fin_wip["TASK_ID"], "2")
        self.assertIn("--fact resume_wip=true", e_fin_wip["NEXT_CMD"])

        # local with 0 commits ahead of since2: resume_wip=true unambiguously picks implement; resume_wip=fixer stops cleanly.
        l_imp = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--plan", plan_rel, "--task-id", "2", "--since", since2,
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual(l_imp["STATE"], "implement")
        self.assertIn("--resume-wip", l_imp["NEXT_CMD"])

        l_fix_noc = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--plan", plan_rel, "--task-id", "2", "--since", since2,
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=fixer",
            ).stdout
        )
        self.assertEqual(l_fix_noc["STATE"], "dirty_unresumable")
        self.assertIn("--fact resume_wip=implementer", l_fix_noc["next"])

        # local with >0 unverified commits ahead + dirty edit: resume_wip=true asks which writer stopped instead of guessing implementer.
        l_ambig = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual((l_ambig["STATE"], l_ambig["ACTION"]), ("ask_resume_role", "ask_user"))
        self.assertIn("--fact resume_wip=implementer", l_ambig["next"])
        self.assertIn("--fact resume_wip=fixer", l_ambig["next"])

        # Explicit role disambiguates directly to implement or fix_turn.
        l_exp_imp = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=implementer",
            ).stdout
        )
        self.assertEqual(l_exp_imp["STATE"], "implement")
        self.assertIn("--resume-wip", l_exp_imp["NEXT_CMD"])

        l_exp_fix = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--plan", plan_rel, "--task-id", "2",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=fixer",
            ).stdout
        )
        self.assertEqual(l_exp_fix["STATE"], "fix_turn")
        self.assertIn("--resume-wip", l_exp_fix["NEXT_CMD"])

        # When HEAD is already gated (implementer finished, Pass 1 ran), resume_wip=true unambiguously picks fix_turn.
        os.unlink(wip_file)
        self._git("checkout", "-q", "HEAD", "--", plan_rel)
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/wip").returncode, 0)
        with open(wip_file, "w", encoding="utf-8") as f:
            f.write("fixer_wip = 1\n")
        l_gated_fix = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local", "--branch", "feat/wip", "--base", "main",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual(l_gated_fix["STATE"], "fix_turn")
        self.assertIn("--resume-wip", l_gated_fix["NEXT_CMD"])

        # pr: pr_state=none -> implement (and resume_wip=fixer stops cleanly).
        pr_imp = json.loads(
            self._bs(
                "--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main",
                "--plan", plan_rel, "--task-id", "2",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual(pr_imp["STATE"], "implement")
        self.assertIn("--resume-wip", pr_imp["NEXT_CMD"])

        pr_fix_nopr = json.loads(
            self._bs(
                "--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=fixer",
            ).stdout
        )
        self.assertEqual(pr_fix_nopr["STATE"], "dirty_unresumable")
        self.assertIn("--fact resume_wip=implementer", pr_fix_nopr["next"])

        # pr: in-review with resume_wip=true alone does NOT loop back to interrupted_worker; it tells the caller what's missing.
        ph = "*Automated AI review & fix cycle in progress...*"
        self._write_pr("OPEN", True, f"## Review Status: {ph}")
        pr_inrev_auto = json.loads(
            self._bs(
                "--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main",
                "--host", "claude", "--reachable", "claude", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual(pr_inrev_auto["STATE"], "dirty_unresumable")
        self.assertIn("--fact resume_wip=fixer", pr_inrev_auto["next"])
        self.assertIn("--fact triage_status=needs-fix", pr_inrev_auto["next"])

        # pr: in-review with resume_wip=fixer (or triage_status=needs-fix + resume_wip=true) routes to fix_turn with --plan & --resume-wip.
        for extra_facts in (
            ("--fact", "resume_wip=fixer"),
            ("--fact", "triage_status=needs-fix", "--fact", "resume_wip=true"),
        ):
            pr_fix = json.loads(
                self._bs(
                    "--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main",
                    "--plan", plan_rel, "--task-id", "2",
                    "--host", "claude", "--reachable", "claude", *extra_facts,
                ).stdout
            )
            self.assertEqual(pr_fix["STATE"], "fix_turn", extra_facts)
            self.assertIn(f'--plan "{plan_rel}" --task-id "2" --resume-wip', pr_fix["NEXT_CMD"])

        # pr: untracked draft or fix-used PR stops cleanly in dirty_unresumable without suggesting --fact resume_wip=true again.
        self._write_pr("OPEN", True, "plain draft without review placeholder")
        pr_draft = json.loads(
            self._bs("--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main", "--fact", "resume_wip=true").stdout
        )
        self.assertEqual(pr_draft["STATE"], "dirty_unresumable")
        self.assertIn("`draft`", pr_draft["next"])
        self.assertNotIn("--fact resume_wip=true", pr_draft["next"])

        # pr: BLOCKED_BY_DEFECTS without user_granted tells the caller to pass user_granted=true; with user_granted routes to user_granted_fix.
        self._write_pr("OPEN", True, "## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)")
        pr_blk_nogrant = json.loads(
            self._bs("--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main", "--fact", "resume_wip=true").stdout
        )
        self.assertEqual(pr_blk_nogrant["STATE"], "dirty_unresumable")
        self.assertIn("--fact user_granted=true", pr_blk_nogrant["next"])

        pr_ug = json.loads(
            self._bs(
                "--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main",
                "--plan", plan_rel, "--task-id", "2",
                "--host", "claude", "--reachable", "claude", "--fact", "user_granted=true", "--fact", "resume_wip=fixer",
            ).stdout
        )
        self.assertEqual(pr_ug["STATE"], "user_granted_fix")
        self.assertIn(f'--plan "{plan_rel}" --task-id "2" --resume-wip', pr_ug["NEXT_CMD"])

        # Once the fresh worker commits cleanly, --plan flows through verify_commits and --resume-wip disappears.
        self._clear_pr()
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# WIP\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1: first\n- [x] Task 2: second\n"
            )
        self._git("add", "wip.py", plan_rel)
        self._git("commit", "-q", "-m", "feat(wip): second (Task 2)")
        pr_ver = json.loads(
            self._bs("--json", "next", "--workflow", "pr", "--branch", "feat/wip", "--base", "main", "--plan", plan_rel, "--fact", "resume_wip=true").stdout
        )
        self.assertEqual(pr_ver["STATE"], "verify_commits")
        self.assertIn(f'--plan "{plan_rel}"', pr_ver["NEXT_CMD"])
        self.assertNotIn("--resume-wip", pr_ver["NEXT_CMD"])

    def test_exec_legacy_phase_pr_boundary_and_dirty_mark_reviewed(self) -> None:
        self._init_bare_origin()
        plan_rel = "plans/leg-plan.md"
        plan_file = os.path.join(self.repo, plan_rel)
        os.makedirs(os.path.dirname(plan_file), exist_ok=True)
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Legacy Phase Plan\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n"
                "### Phase 1: Old\n- [ ] Task 1.1: phase one work\n\n"
                "### Phase 2: New\n- [ ] Task 2.1: task two work\n- [ ] Task 2.2: task three work\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "docs(leg): add plan")
        self._git("push", "-q", "origin", "main")

        self.assertEqual(self._bs("plan", "branch", plan_rel).returncode, 0)
        # Simulate a legacy phase PR merged on GitHub, followed by an origin/main sync merge.
        self._git("checkout", "-q", "-b", "feat/leg-phase-1")
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Legacy Phase Plan\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n"
                "### Phase 1: Old\n- [x] Task 1.1: phase one work\n\n"
                "### Phase 2: New\n- [ ] Task 2.1: task two work\n- [ ] Task 2.2: task three work\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "feat(leg): phase one (Task 1.1)")
        self._git("checkout", "-q", "feat/leg")
        self._git("merge", "-q", "--no-ff", "feat/leg-phase-1", "-m", "Merge pull request #484 from seriva/feat/leg-phase-1")
        self._git("branch", "-D", "feat/leg-phase-1")

        self._git("checkout", "-q", "main")
        self.commit_file(self.repo, "main_sync.txt", "sync\n", "docs: sync main")
        self._git("push", "-q", "origin", "main")
        self._git("checkout", "-q", "feat/leg")
        self._git("merge", "-q", "--no-edit", "origin/main")
        synced_head = self._git("rev-parse", "HEAD")

        # Wipe any state checkpoint (e.g. fresh container/clone) and verify exec advances past the legacy phase PR + main sync to Task 2.1.
        shutil.rmtree(os.path.join(self.env["XDG_STATE_HOME"], "bootstrap", "runs"), ignore_errors=True)
        e_next = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_next["STATE"], "run_task")
        self.assertEqual(e_next["TASK_ID"], "2.1")
        self.assertEqual(e_next["RESUME"], "false")
        self.assertIn(f'--since "{synced_head}"', e_next["NEXT_CMD"])

        # A commit after the phase PR is still detected as unreviewed (Task 2.1), never skipped.
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Legacy Phase Plan\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n"
                "### Phase 1: Old\n- [x] Task 1.1: phase one work\n\n"
                "### Phase 2: New\n- [x] Task 2.1: task two work\n- [ ] Task 2.2: task three work\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "feat(leg): task two (Task 2.1)")
        t21_head = self._git("rev-parse", "HEAD")
        e_unrev = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual((e_unrev["STATE"], e_unrev["TASK_ID"], e_unrev["RESUME"]), ("run_task", "2.1", "true"))

        # With uncommitted Task 2.2 WIP on top, restoring the lost checkpoint via `--head HEAD` lets exec resume Task 2.2 cleanly.
        wip_path = os.path.join(self.repo, "t22.py")
        with open(wip_path, "w", encoding="utf-8") as f:
            f.write("t22 = 1\n")
        mr = self._bs("verify", "mark-reviewed", "--branch", "feat/leg", "--head", "HEAD")
        self.assertEqual(mr.returncode, 0, mr.stderr)
        e_t22 = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "resume_wip=true").stdout)
        self.assertEqual((e_t22["STATE"], e_t22["TASK_ID"], e_t22["RESUME"]), ("run_task", "2.2", "true"))
        self.assertIn(f'--since "{t21_head}" --fact resume_wip=true', e_t22["NEXT_CMD"])

    def test_exec_final_review_cycle_before_finalize_plan(self) -> None:
        self._init_bare_origin()
        plan_rel = "plans/finrev-plan.md"
        plan_file = os.path.join(self.repo, plan_rel)
        os.makedirs(os.path.dirname(plan_file), exist_ok=True)
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Final Review Plan\n\n**Status:** Draft\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [ ] Task 1.1: build feature\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "docs(finrev): add plan")
        self._git("push", "-q", "origin", "main")

        self.assertEqual(self._bs("plan", "branch", plan_rel).returncode, 0)
        models_env = os.path.join(self.env["XDG_CONFIG_HOME"], "bootstrap", "models.env")
        os.makedirs(os.path.dirname(models_env), exist_ok=True)
        with open(models_env, "w", encoding="utf-8") as f:
            f.write(
                'BS_IMPLEMENTER="pi:strata/qwen4"\n'
                'BS_REVIEWER="pi:strata/qwen4"\n'
                'BS_IMPLEMENTER_HIGH="claude:claude-sonnet@high"\n'
                'BS_REVIEWER_HIGH="claude:claude-opus@high"\n'
            )

        # Open plan with --tier high keeps --tier high in both NEXT_CMD and emitted RULES.
        e_open_hi = json.loads(self._bs("--json", "next", "--workflow", "exec", "--tier", "high").stdout)
        self.assertEqual(e_open_hi["STATE"], "run_task")
        self.assertIn("--tier high", e_open_hi["NEXT_CMD"])
        self.assertTrue(any("--tier high" in r and "--since" in r for r in e_open_hi["RULES"]), e_open_hi["RULES"])
        self.assertTrue(any("next --workflow exec --tier high" in r for r in e_open_hi["RULES"]), e_open_hi["RULES"])

        # Implement Task 1.1 and check it off; per-task review must still run before final_review.
        self.commit_file(self.repo, "feat.py", "x = 1\n", "feat(finrev): task 1.1")
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(
                "# Final Review Plan\n\n**Status:** In Progress\n**Base branch:** main\n\n"
                "## Implementation Tasks\n\n- [x] Task 1.1: build feature\n"
            )
        self._git("add", plan_rel)
        self._git("commit", "-q", "-m", "docs(finrev): check Task 1.1")

        e_task = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual((e_task["STATE"], e_task["TASK_ID"], e_task["RESUME"]), ("run_task", "1.1", "true"))

        # Complete per-task review (plus a follow-ups commit so head_gated is false for HEAD).
        self.commit_file(self.repo, "plans/follow-ups.md", "- item\n", "docs(finrev): record review follow-ups")
        self.assertEqual(self._bs("verify", "mark-reviewed", "--branch", "feat/finrev").returncode, 0)

        # Running exec with --tier high skips redundant final_review (tasks already ran on high tier).
        e_high = json.loads(self._bs("--json", "next", "--workflow", "exec", "--tier", "high").stdout)
        self.assertEqual(e_high["STATE"], "finalize_plan")
        self.assertEqual(e_high["TIER"], "high")

        # Default low-tier exec routes to final_review at --tier high over the full branch diff.
        e_fin = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_fin["STATE"], "final_review")
        self.assertEqual(e_fin["TIER"], "low")
        self.assertEqual(e_fin["FINAL_REVIEWER"], "claude:claude-opus@high")
        self.assertIn("--tier high --fact final_review=true", e_fin["NEXT_CMD"])
        self.assertNotIn("--since", e_fin["NEXT_CMD"])

        # Driving local with --tier high --fact final_review=true skips head_unverified and dispatches Pass 1 to BS_REVIEWER_HIGH.
        l_p1 = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true",
            ).stdout
        )
        self.assertEqual(l_p1["STATE"], "pass1_review")
        self.assertEqual((l_p1["PROVIDER"], l_p1["MODEL"]), ("claude", "claude-opus"))
        self.assertIn("git diff origin/main...HEAD", l_p1["NEXT_CMD"])

        # Pass 1 needs-fix -> fix_turn dispatches to BS_IMPLEMENTER_HIGH (fixer = active tier's implementer).
        l_fix = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "review_status=needs-fix",
            ).stdout
        )
        self.assertEqual(l_fix["STATE"], "fix_turn")
        self.assertEqual((l_fix["PROVIDER"], l_fix["MODEL"]), ("claude", "claude-sonnet"))

        # Interrupted fixer WIP during final_review resumes directly into final_review -> fix_turn.
        with open(os.path.join(self.repo, "feat.py"), "w", encoding="utf-8") as f:
            f.write("x = 2\n")
        e_dirty = json.loads(self._bs("--json", "next", "--workflow", "exec", "--fact", "resume_wip=true").stdout)
        self.assertEqual((e_dirty["STATE"], e_dirty["RESUME"]), ("final_review", "true"))
        l_res = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "resume_wip=true",
            ).stdout
        )
        self.assertEqual(l_res["STATE"], "fix_turn")
        # resume_wip=implementer during final_review stops in dirty_unresumable (never emits broken prompt implementer).
        l_bad_wip = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "resume_wip=implementer",
            ).stdout
        )
        self.assertEqual(l_bad_wip["STATE"], "dirty_unresumable")
        self.assertIn("resume_wip=fixer", l_bad_wip["next"])

        # Commit fix: fix_head_unverified must still enforce verify_commits before Pass 2!
        self._git("add", "feat.py")
        self._git("commit", "-q", "-m", "fix(finrev): address final review finding")
        fix_sha = self._git("rev-parse", "--short", "HEAD")
        l_ver = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "fix_used=true", "--fact", f"fix_shas={fix_sha}",
            ).stdout
        )
        self.assertEqual(l_ver["STATE"], "verify_commits")
        self.assertEqual(l_ver["VERIFY_ROLE"], "fixer")

        # Mark gated -> Pass 2 -> clean -> done instructs verify mark-final-reviewed.
        self.assertEqual(self._bs("verify", "mark-gated", "--branch", "feat/finrev").returncode, 0)
        l_p2 = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "fix_used=true", "--fact", f"fix_shas={fix_sha}",
            ).stdout
        )
        self.assertEqual(l_p2["STATE"], "pass2_review")
        self.assertEqual((l_p2["PROVIDER"], l_p2["MODEL"]), ("claude", "claude-opus"))

        l_done = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true", "--fact", "fix_used=true", "--fact", f"fix_shas={fix_sha}",
                "--fact", "pass2_status=clean",
            ).stdout
        )
        self.assertEqual(l_done["STATE"], "done")
        self.assertIn("verify mark-final-reviewed", l_done["next"])

        # Even if restarted before mark-final-reviewed, exec still resumes final_review (never per-task run_task).
        e_still = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_still["STATE"], "final_review")

        # Mark final reviewed -> exec advances to finalize_plan!
        mfr = self._bs("verify", "mark-final-reviewed", "--branch", "feat/finrev")
        self.assertEqual(mfr.returncode, 0, mfr.stderr)
        self.assertIn("FINAL_REVIEWED=true", mfr.stdout)
        e_done = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_done["STATE"], "finalize_plan")

        # Base-branch sync merge in finalize_plan must NOT invalidate final_reviewed_head and retrigger final_review.
        self._git("checkout", "-q", "main")
        self.commit_file(self.repo, "upstream.txt", "sync\n", "docs: advance main")
        self._git("push", "-q", "origin", "main")
        self._git("checkout", "-q", "feat/finrev")
        self._git("merge", "-q", "--no-edit", "origin/main")
        e_synced = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_synced["STATE"], "finalize_plan")

        # A finishing plan branch with 0 commits ahead of origin/main goes straight to finalize_plan (never final_review -> implement).
        self._git("checkout", "-q", "main")
        self._git("merge", "-q", "--ff-only", "feat/finrev")
        self._git("push", "-q", "origin", "main")
        self._git("checkout", "-q", "feat/finrev")
        e_zero = json.loads(self._bs("--json", "next", "--workflow", "exec").stdout)
        self.assertEqual(e_zero["STATE"], "finalize_plan")
        l_zero = json.loads(
            self._bs(
                "--json", "next", "--workflow", "local",
                "--branch", "feat/finrev", "--base", "main", "--plan", plan_rel,
                "--host", "pi", "--reachable", "pi,claude", "--tier", "high",
                "--fact", "final_review=true",
            ).stdout
        )
        self.assertEqual(l_zero["STATE"], "done")


if __name__ == "__main__":
    unittest.main()
