"""bs role resolve routing, models.env role settings, bs models, and the CLI contract: every non-zero exit ends in a
`next:` line, never a traceback."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import BsTestCase  # noqa: E402

SONNET, OPUS, HYDROGEN = "claude-sonnet-5-5", "claude-opus-5-5", "gemini-4-hydrogen"
QWEN, SWIFT = "strata/qwen4-iq3", "strata/swift-qwen4-iq3"

# (args, expected KEY=value fields), with no models.env: every role runs on the host unless a flag says otherwise.
ROUTES = [
    (("--host", "claude", "--host-model", SONNET, "--role", "implementer", "--reachable", "claude,agy"),
     {"PROVIDER": "claude", "VIA": "delegate_task", "MODEL": SONNET, "EFFORT": "high", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
    # No --host-model: dispatch without a model (the provider's default).
    (("--host", "claude", "--role", "implementer", "--reachable", "claude"),
     {"PROVIDER": "claude", "MODEL": "none", "EFFORT": "high"}),
    (("--host", "claude", "--host-model", SONNET, "--role", "fixer", "--reachable", "claude"),
     {"PROVIDER": "claude", "MODEL": SONNET, "EFFORT": "high", "ON_UNAVAILABLE": "stop"}),
    (("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--reachable", "claude"),
     {"PROVIDER": "claude", "MODEL": SONNET, "EFFORT": "high", "ON_UNAVAILABLE": "pending-review"}),
    # Flags take <provider>[:<model>][@<effort>]; "host" is the host tool; a model may contain ":".
    (("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--reviewer", "agy", "--reachable", "claude,agy"),
     {"PROVIDER": "agy", "MODEL": "none"}),
    (("--host", "claude", "--role", "reviewer", "--reviewer", f"agy:{HYDROGEN}", "--reachable", "claude,agy"),
     {"PROVIDER": "agy", "MODEL": HYDROGEN}),
    (("--host", "claude", "--host-model", SONNET, "--role", "reviewer", "--reviewer", f"host:{OPUS}", "--reachable", "claude"),
     {"PROVIDER": "claude", "MODEL": OPUS}),
    (("--host", "pi", "--role", "reviewer", "--reviewer", "pi:ollama/qwen:7b", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": "ollama/qwen:7b"}),
    # The fixer runs the implementer's route unless it has its own.
    (("--host", "claude", "--role", "fixer", "--implementer", "codex:gpt-6.1-terra", "--reachable", "codex"),
     {"PROVIDER": "codex", "MODEL": "gpt-6.1-terra", "EFFORT": "high"}),
    (("--host", "claude", "--role", "fixer", "--implementer", "codex:gpt-6.1-terra", "--fixer", f"claude:{OPUS}", "--reachable", "claude,codex"),
     {"PROVIDER": "claude", "MODEL": OPUS}),
    # Outside T3 Code an orchestrated review waits for one.
    (("--host", "claude", "--role", "reviewer"),
     {"VIA": "pending-review", "MODEL": "none"}),
    # T3 Code raw provider names in --reachable normalize to claude / agy / codex.
    (("--host", "claude", "--role", "reviewer", "--reviewer", "agy", "--reachable", "claudeAgent,antigravity"),
     {"PROVIDER": "agy", "VIA": "delegate_task"}),
    (("--host", "claude", "--role", "reviewer", "--reviewer", "codex", "--reachable", "claudeAgent,openai"),
     {"PROVIDER": "codex", "VIA": "delegate_task"}),
    (("--host", "pi", "--host-model", QWEN, "--role", "implementer", "--reachable", "pi"),
     {"PROVIDER": "pi", "VIA": "delegate_task", "MODEL": QWEN, "EFFORT": "high", "ON_UNAVAILABLE": "stop", "NOTE": "none"}),
]

# (args, exit code, text in the next: line)
REFUSALS = [
    (("--host", "claude", "--role", "implementer"), 3, "delegate_task"),
    (("--host", "claude", "--role", "reviewer", "--reviewer", "agy"), 3, "delegate_task"),
    (("--host", "claude", "--role", "reviewer", "--reviewer", "agy", "--reachable", "claude"), 3, "unavailable via delegate_task"),
    (("--host", "pi", "--role", "reviewer", "--reviewer", "pi", "--reachable", "claude"), 3, "unavailable via delegate_task"),
    (("--host", "claude", "--role", "implementer", "--implementer", "gpt:x", "--reachable", "claude"), 2, "fix --implementer"),
    (("--host", "claude", "--role", "phase-implementer", "--reachable", "claude"), 2, "fix the call"),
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

    def test_refusals(self) -> None:
        for args, code, text in REFUSALS:
            with self.subTest(args=" ".join(args)):
                res = self.resolve(*args)
                self.assertCode(res, code)
                self.assertNext(res, text)


PI_ROLES = f'BS_IMPLEMENTER="pi:{QWEN}"\nBS_REVIEWER="pi:{SWIFT}"\n'

# (user models.env, args, expected fields)
SETTING_ROUTES = [
    # A role setting beats the host's current model; an unset fixer follows the implementer.
    (PI_ROLES, ("--host", "pi", "--host-model", "strata/other", "--role", "implementer", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": QWEN, "ON_UNAVAILABLE": "stop"}),
    (PI_ROLES, ("--host", "pi", "--role", "reviewer", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": SWIFT, "EFFORT": "high", "ON_UNAVAILABLE": "pending-review"}),
    (PI_ROLES, ("--host", "pi", "--role", "fixer", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": QWEN, "EFFORT": "high"}),
    (PI_ROLES + f'BS_FIXER="claude:{OPUS}"\n', ("--host", "pi", "--role", "fixer", "--reachable", "pi,claude"),
     {"PROVIDER": "claude", "MODEL": OPUS, "ON_UNAVAILABLE": "stop"}),
    # Flags beat settings.
    (PI_ROLES, ("--host", "pi", "--role", "reviewer", "--reviewer", "pi:strata/other", "--reachable", "pi"),
     {"MODEL": "strata/other"}),
    # "host" without a model runs the host's current model.
    ('BS_REVIEWER="host"\n', ("--host", "pi", "--host-model", QWEN, "--role", "reviewer", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": QWEN}),
    # A route's @<effort> sets the role's effort, else the role's default; the fixer borrows the implementer's
    # provider and model but never its effort; a non-effort tail after "@" stays part of the model.
    (f'BS_IMPLEMENTER="pi:{QWEN}@High"\n', ("--host", "pi", "--role", "implementer", "--reachable", "pi"),
     {"MODEL": QWEN, "EFFORT": "high"}),
    (f'BS_IMPLEMENTER="pi:{QWEN}@low"\n', ("--host", "pi", "--role", "fixer", "--reachable", "pi"),
     {"MODEL": QWEN, "EFFORT": "high"}),
    (PI_ROLES + f'BS_FIXER="pi:{QWEN}@xhigh"\n', ("--host", "pi", "--role", "fixer", "--reachable", "pi"),
     {"MODEL": QWEN, "EFFORT": "xhigh"}),
    (f'BS_REVIEWER="pi:{SWIFT}@medium"\n', ("--host", "pi", "--role", "reviewer", "--reachable", "pi"),
     {"MODEL": SWIFT, "EFFORT": "medium"}),
    ('BS_REVIEWER="host@max"\n', ("--host", "pi", "--host-model", QWEN, "--role", "reviewer", "--reachable", "pi"),
     {"PROVIDER": "pi", "MODEL": QWEN, "EFFORT": "max"}),
    ('BS_REVIEWER="claude:claude-vertex@20260101"\n', ("--host", "pi", "--role", "reviewer", "--reachable", "pi,claude"),
     {"MODEL": "claude-vertex@20260101", "EFFORT": "high"}),
    ('BS_REVIEWER="claude:m@latest"\n', ("--host", "pi", "--role", "reviewer", "--reachable", "pi,claude"),
     {"MODEL": "m@latest", "EFFORT": "high"}),
    (f'BS_REVIEWER="pi:{SWIFT}@low"\n', ("--host", "pi", "--role", "reviewer", "--reviewer", f"pi:{SWIFT}", "--reachable", "pi"),
     {"MODEL": SWIFT, "EFFORT": "high"}),
    (PI_ROLES, ("--host", "pi", "--role", "implementer", "--implementer", "pi:strata/other@minimal", "--reachable", "pi"),
     {"MODEL": "strata/other", "EFFORT": "minimal"}),
    # A reviewer from models.env that is unreachable pauses the run for review instead of failing it.
    (f'BS_REVIEWER="claude:{OPUS}"\n', ("--host", "pi", "--role", "reviewer", "--reachable", "pi"),
     {"PROVIDER": "claude", "VIA": "pending-review", "NOTE": "claude (BS_REVIEWER) is not reachable via delegate_task; report PENDING_REVIEW"}),
]

# (user models.env, args, exit code, text in the next: line)
SETTING_REFUSALS = [
    (f'BS_IMPLEMENTER="claude:{OPUS}"\n', ("--host", "pi", "--role", "implementer", "--reachable", "pi"), 3, "change BS_IMPLEMENTER"),
    (f'BS_IMPLEMENTER="claude:{OPUS}"\n', ("--host", "pi", "--role", "fixer", "--reachable", "pi"), 3, "change BS_IMPLEMENTER"),
    ('BS_REVIEWER="gpt:x"\n', ("--host", "pi", "--role", "reviewer", "--reachable", "pi"), 2, "fix BS_REVIEWER"),
]


class ModelSettingsTests(BsTestCase):
    def user_models(self, content: str) -> None:
        self.write(os.path.join(self.env["XDG_CONFIG_HOME"], "bootstrap", "models.env"), content)

    def test_setting_routes(self) -> None:
        for content, args, want in SETTING_ROUTES:
            with self.subTest(models=content, args=" ".join(args)):
                self.user_models(content)
                res = self.run_bs(self.sandbox, "role", "resolve", *args, check_tree=False)
                self.assertCode(res, 0)
                self.assertEqual({k: res.field(k) for k in want}, want)

    def test_setting_refusals(self) -> None:
        for content, args, code, text in SETTING_REFUSALS:
            with self.subTest(models=content, args=" ".join(args)):
                self.user_models(content)
                res = self.run_bs(self.sandbox, "role", "resolve", *args, check_tree=False)
                self.assertCode(res, code)
                self.assertNext(res, text)

    def models(self, *args: str, home: str = "") -> dict:
        res = self.run_bs(self.sandbox, "--json", "models", *args, env={"HOME": home} if home else None, check_tree=False)
        self.assertCode(res, 0)
        return json.loads(res.out)

    def test_models_report(self) -> None:
        self.user_models(f'BS_IMPLEMENTER="pi:{QWEN}"\nBS_REVIEWER="pi:{SWIFT}@max"\nBS_FIXER="pi:strata/missing@low"\nBS_MODEL_PI="old-style"\n')
        home = self.mkdtemp("home.")
        self.write(os.path.join(home, ".pi", "agent", "models.json"),
                   json.dumps({"providers": {"strata": {"models": [{"id": "qwen4-iq3"}, {"id": "swift-qwen4-iq3"}]}}}))
        report = self.models("--host", "pi", "--reachable", "pi", home=home)
        self.assertEqual(report["settings"], {
            "BS_IMPLEMENTER": f"pi:{QWEN}", "BS_REVIEWER": f"pi:{SWIFT}@max", "BS_FIXER": "pi:strata/missing@low",
        })
        self.assertEqual({r: (v["PROVIDER"], v["MODEL"], v["EFFORT"], v["FROM"]) for r, v in report["routes"].items()}, {
            "implementer": ("pi", QWEN, "high", "BS_IMPLEMENTER"), "reviewer": ("pi", SWIFT, "max", "BS_REVIEWER"),
            "fixer": ("pi", "strata/missing", "low", "BS_FIXER"),
        })
        warnings = report["warnings"]
        self.assertEqual(len(warnings), 2, warnings)
        self.assertIn("BS_MODEL_PI is no longer read", warnings[0])
        self.assertIn('BS_FIXER "pi:strata/missing": Pi provider "strata" has no model "missing"', warnings[1])

        text = self.run_bs(self.sandbox, "models", check_tree=False)
        self.assertCode(text, 0)
        self.assertIn("Pass --host <provider>", text.out)
        self.assertRegex(text.out, rf"BS_REVIEWER +pi:{SWIFT}@max\n")
        text = self.run_bs(self.sandbox, "models", "--host", "pi", "--reachable", "pi", check_tree=False)
        self.assertRegex(text.out, rf"reviewer +pi:{SWIFT} +effort max ")
        # A plain word after "@" that is not an effort stays in the model name, with a warning (likely a typo).
        self.user_models(f'BS_IMPLEMENTER="pi:{QWEN}@hgih "\nBS_REVIEWER="claude:m@20260101"\n')
        report = self.models("--host", "pi", "--reachable", "pi", home=home)
        self.assertEqual(report["routes"]["implementer"]["MODEL"], f"{QWEN}@hgih")
        self.assertEqual(report["warnings"][0], f'BS_IMPLEMENTER "pi:{QWEN}@hgih": "@hgih" is not an effort '
                         "(off, minimal, low, medium, high, xhigh, max), so it is read as part of the model name")
        self.assertFalse(any("@20260101" in w for w in report["warnings"]), "a dated model is no typo")

    def test_models_warns_when_the_reviewer_reviews_its_own_route(self) -> None:
        for content, writers in (
            ("", ["implementer", "fixer"]),
            (PI_ROLES, []),
            (PI_ROLES + f'BS_FIXER="pi:{SWIFT}"\n', ["fixer"]),
        ):
            with self.subTest(models=content):
                self.user_models(content)
                warnings = self.models("--host", "pi", "--host-model", QWEN)["warnings"]
                flagged = [w.split(" both run")[0].removeprefix("reviewer and ") for w in warnings if " both run " in w]
                self.assertEqual(flagged, writers)


class NextLineContractTests(BsTestCase):
    """Called wrongly (no arguments, a bogus argument) or outside a git work tree, every command must end its
    stderr with `next: <action>` whenever it exits non-zero. bs gate run passes a wrapped command's exit code
    through, so only its usage error counts."""

    COMMANDS = ("tree", "branch", "commit", "plan", "review", "pr", "worktree", "diff", "role", "models", "verify", "gate", "schema", "next", "prompt", "init", "sync", "install")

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
