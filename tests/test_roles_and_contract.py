"""bs role resolve routing, and the CLI contract: every non-zero exit ends in a `next:` line, never a traceback."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import BsTestCase  # noqa: E402

SONNET, OPUS, FABLE = "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"
HYDROGEN, NEON = "gemini-4-hydrogen", "gemini-4-neon"
QWEN = "strata/qwen4-35b-a3b-gsq-rco-iq3_xxs"

# (args, expected KEY=value fields). Model names are the defaults in workflows/shared/models.env.
ROUTES = [
    (("--host", "claude", "--host-model", SONNET, "--role", "implementer", "--reachable", "claude,agy"),
     {"PROVIDER": "claude", "VIA": "delegate_task", "MODEL": SONNET, "EFFORT": "medium", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    (("--host", "claude", "--role", "phase-implementer", "--reachable", "claude"),
     {"MODEL": SONNET, "EFFORT": "medium"}),
    (("--host", "claude", "--host-model", SONNET, "--role", "fixer", "--reachable", "claude,agy"),
     {"VIA": "delegate_task", "MODEL": OPUS, "EFFORT": "high", "ON_UNAVAILABLE": f"fallback:delegate_task:{SONNET}"}),
    (("--host", "claude", "--host-model", OPUS, "--role", "fixer", "--reachable", "claude"),
     {"MODEL": OPUS, "EFFORT": "high", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    (("--host", "claude", "--host-model", SONNET, "--role", "fixer", "--implementer-model", FABLE, "--has-delegate"),
     {"VIA": "delegate_task", "MODEL": FABLE, "ON_UNAVAILABLE": "stop"}),
    (("--host", "agy", "--host-model", HYDROGEN, "--role", "fixer", "--reachable", "agy,claude"),
     {"VIA": "delegate_task", "MODEL": NEON, "EFFORT": "high", "ON_UNAVAILABLE": f"fallback:delegate_task:{HYDROGEN}"}),
    (("--host", "agy", "--host-model", NEON, "--role", "fixer", "--reachable", "agy"),
     {"MODEL": NEON, "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    (("--host", "claude", "--role", "reviewer", "--pairing", "--reachable", "claude,agy"),
     {"PROVIDER": "agy", "VIA": "delegate_task", "MODEL": HYDROGEN, "EFFORT": "high", "ON_UNAVAILABLE": "pending-review"}),
    (("--host", "agy", "--role", "reviewer", "--pairing", "--reachable", "claude,agy"),
     {"PROVIDER": "claude", "MODEL": SONNET}),
    (("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--pairing", "--reachable", "claude"),
     {"PROVIDER": "claude", "VIA": "delegate_task"}),
    (("--host", "claude", "--role", "reviewer"),
     {"VIA": "pending-review", "MODEL": "none"}),
    (("--host", "claude", "--role", "fixer", "--implementer", "codex", "--reachable", "codex"),
     {"PROVIDER": "codex", "MODEL": "gpt-6.2-sol", "ON_UNAVAILABLE": "fallback:delegate_task:gpt-6.1-terra"}),
    # T3 Code raw provider names in --reachable normalize to claude / agy / codex.
    (("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--pairing", "--reachable", "claudeAgent,antigravity"),
     {"PROVIDER": "agy"}),
    (("--host", "claude", "--host-model", SONNET, "--role", "fixer", "--reachable", "claudeAgent,antigravity"),
     {"PROVIDER": "claude", "EFFORT": "high"}),
    (("--host", "claude", "--role", "reviewer", "--pairing", "--reachable", "claudeAgent,openai"),
     {"PROVIDER": "codex"}),
    # Pi as a first-class host provider.
    (("--host", "pi", "--host-model", QWEN, "--role", "implementer", "--reachable", "pi"),
     {"PROVIDER": "pi", "VIA": "delegate_task", "MODEL": QWEN, "EFFORT": "medium", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    (("--host", "pi", "--role", "phase-implementer", "--reachable", "pi"),
     {"MODEL": QWEN}),
    (("--host", "pi", "--host-model", QWEN, "--role", "fixer", "--reachable", "pi"),
     {"MODEL": QWEN, "EFFORT": "high", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    (("--host", "claude", "--role", "reviewer", "--pairing", "--reachable", "claude,pi"),
     {"PROVIDER": "pi", "MODEL": QWEN}),
    (("--host", "pi", "--role", "reviewer", "--pairing", "--reachable", "pi,claude"),
     {"PROVIDER": "claude"}),
]

# (args, exit code, text in the next: line)
REFUSALS = [
    (("--host", "claude", "--role", "implementer"), 3, "delegate_task"),
    (("--host", "claude", "--role", "reviewer", "--reviewer", "agy"), 3, "delegate_task"),
    (("--host", "claude", "--role", "reviewer", "--reviewer", "agy", "--reachable", "claude"), 3, "unavailable via delegate_task"),
    (("--host", "pi", "--role", "reviewer", "--reviewer", "pi", "--reachable", "claude"), 3, "unavailable via delegate_task"),
    (("--host", "bogus", "--role", "fixer"), 2, "fix the call"),
]


class RoleResolveTests(BsTestCase):
    def resolve(self, *args: str, env: dict[str, str] | None = None):
        return self.run_bs(self.sandbox, "role", "resolve", *args, env=env, check_tree=False)

    def test_routes(self) -> None:
        for args, want in ROUTES:
            with self.subTest(args=" ".join(args)):
                res = self.resolve(*args)
                self.assertCode(res, 0)
                self.assertEqual({k: res.field(k) for k in want}, want)

    def test_notes(self) -> None:
        res = self.resolve("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--pairing", "--reachable", "claude")
        self.assertIn("no other provider reachable", res.field("NOTE"))
        self.assertIn("delegate_task", self.resolve("--host", "claude", "--role", "reviewer").field("NOTE"))

    def test_refusals(self) -> None:
        for args, code, text in REFUSALS:
            with self.subTest(args=" ".join(args)):
                res = self.resolve(*args)
                self.assertCode(res, code)
                self.assertNext(res, text)

    def test_empty_fix_model_disables_escalation(self) -> None:
        models = self.write(os.path.join(self.sandbox, "models.env"), 'BS_FIX_MODEL_CLAUDE=""\n')
        res = self.resolve("--host", "claude", "--host-model", SONNET, "--role", "fixer", "--reachable", "claude", env={"BS_MODELS_ENV": models})
        self.assertEqual({k: res.field(k) for k in ("MODEL", "ON_UNAVAILABLE", "NOTE")}, {"MODEL": SONNET, "ON_UNAVAILABLE": "stop", "NOTE": "none"})


class NextLineContractTests(BsTestCase):
    """Called wrongly (no arguments, a bogus argument) or outside a git work tree, every command must end its
    stderr with `next: <action>` whenever it exits non-zero. bs gate run passes a wrapped command's exit code
    through, so only its usage error counts."""

    COMMANDS = ("tree", "branch", "commit", "plan", "review", "pr", "worktree", "diff", "role", "verify", "gate", "schema", "next", "prompt", "init", "sync", "install")

    def run_contract(self, cwd: str, label: str, *args: str, must_fail: bool) -> None:
        res = self.run_bs(cwd, *args, env={"GIT_CEILING_DIRECTORIES": self.sandbox}, check_tree=False)
        with self.subTest(label):
            self.assertNoTraceback(res)
            if must_fail:
                self.assertNotEqual(res.code, 0, "the bad call was accepted")
            if res.code != 0:
                self.assertRegex(res.next_line, r"^next: .", f"exit {res.code}")

    def test_every_command(self) -> None:
        repo = self.new_repo()
        outside = self.mkdtemp("outside.")
        # The fake gh fails every pr view, so no call reaches a fixture this test never wrote.
        self.gh_file("pr-view.err", "gh: simulated failure\n")
        for cmd in self.COMMANDS:
            # Commands that write outside the repo when called bare are only checked with bad arguments.
            if cmd not in ("init", "sync", "install"):
                self.run_contract(repo, f"bs {cmd} without arguments", cmd, must_fail=False)
            if cmd == "gate":
                continue
            self.run_contract(repo, f"bs {cmd} with a bogus argument", cmd, "--bogus-flag", must_fail=True)
            if cmd not in ("init", "sync", "install"):
                self.run_contract(outside, f"bs {cmd} outside a git work tree", cmd, "feat/x", must_fail=True)

    def test_wrapped_helper_prints_one_next_line(self) -> None:
        repo = self.new_repo()
        res = self.run_bs(repo, "diff", "cleanup", self.mkdtemp("outside."), "1")
        self.assertCode(res, 2)
        self.assertNext(res, "cleanup <pr-workdir> <N>")
        self.assertEqual(sum(ln.startswith("next: ") for ln in res.err.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
