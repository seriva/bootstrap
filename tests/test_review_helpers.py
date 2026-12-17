"""bs review state / set / record / get / ci / check and bs pr ci, against a fake gh."""

from __future__ import annotations

import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from support import BS, BsTestCase  # noqa: E402

PH = "*Automated AI review & fix cycle in progress...*"


class PrCase(BsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.r = self.new_repo()

    def pr(self, state: str, draft: bool, body: str, fixes: int = 0, **extra: str) -> None:
        """Reset the fake gh and serve one PR as gh pr view JSON."""
        self.gh_reset()
        commits = [{"messageHeadline": "feat(plan): implement phase (Task 1.1)"}]
        commits += [{"messageHeadline": "fix(plan): address review feedback"}] * fixes
        self.gh_json("pr-view.json", {"state": state, "isDraft": draft, "baseRefName": "feat/base", "body": body, "commits": commits, **extra})

    def review(self, *args: str, cwd: str = "", env: dict[str, str] | None = None):
        if not args or args[0] not in ("set", "get", "record", "ci", "check", "followups"):
            args = ("state", *args)
        return self.run_bs(cwd or self.r, "review", *args, env=env)

    def pr_body(self) -> str:
        return json.loads(self.read(os.path.join(self.fake, "pr-view.json")))["body"]

    def gate_line(self) -> str:
        return next(ln for ln in self.pr_body().splitlines() if "Gate:" in ln)

    def bin_without_gh(self) -> str:
        """A PATH holding only git, so a gh lookup fails."""
        d = self.mkdtemp("no-gh.")
        os.symlink(shutil.which("git"), os.path.join(d, "git"))
        return d


class ReviewStateTests(PrCase):
    def test_no_pr_and_gh_failure(self) -> None:
        self.gh_file("pr-view.err", 'no pull requests found for branch "feat/x"\n')
        res = self.review("feat/x")
        self.assertEqual((res.code, res.out), (0, "none"))
        self.gh_reset()
        self.gh_file("pr-view.err", "HTTP 502: bad gateway\n")
        res = self.review("feat/x")
        self.assertCode(res, 3)
        self.assertIn("bad gateway", res.err)
        self.assertNext(res, "retry once")
        self.assertCode(self.review(), 2)

    def test_states(self) -> None:
        cases = [
            (("MERGED", False, "**Gate:** PASSED"), "merged feat/base"),
            (("CLOSED", True, PH), "closed feat/base"),
            (("OPEN", True, f"## Review Status: {PH}"), "in-review feat/base"),
            (("OPEN", True, f"## Review Status: {PH}", 1), "fix-used feat/base"),
            (("OPEN", True, "## Review Status\n**Gate:** BLOCKED_BY_DEFECTS (2 passes)", 1), "gated:BLOCKED_BY_DEFECTS feat/base"),
            (("OPEN", True, "**Gate**: BLOCKED_BY_CI"), "gated:BLOCKED_BY_CI feat/base"),
            (("OPEN", True, "**Gate:** PASSED"), "gated:PASSED feat/base"),
            (("OPEN", True, "**Gate:** PASSED (1 pass)\n\n```\n**Gate:** BLOCKED_BY_CI (quoted probe output)\n```"), "gated:PASSED feat/base"),
            (("OPEN", True, "**Gate:** BLOCKED_BY_CI: test"), "gated:BLOCKED_BY_CI feat/base"),
            (("OPEN", True, "**Gate:** PASSED (1 pass; was BLOCKED_BY_DEFECTS)"), "gated:PASSED feat/base"),
            (("OPEN", True, "**Gate:** pending"), "draft feat/base"),
            (("OPEN", True, "**Gate:** PASSED\n\nNotes mention BLOCKED_BY_CI in prose."), "gated:PASSED feat/base"),
            (("OPEN", True, "Notes mention BLOCKED_BY_CI without any Gate line."), "draft feat/base"),
            (("OPEN", False, "**Gate:** PASSED"), "ready feat/base"),
            (("OPEN", True, "Opened by hand. PASSED in prose is not a Gate."), "draft feat/base"),
        ]
        for pr_args, want in cases:
            with self.subTest(body=pr_args[2]):
                self.pr(*pr_args)
                self.assertEqual(self.review("feat/x").out, want)
        self.assertEqual(self.gh_calls("pr view feat/x --json state,isDraft,baseRefName,body,commits"), 1)

    def test_missing_gh(self) -> None:
        self.pr("OPEN", True, PH)
        res = self.run_bs(self.r, "review", "state", "feat/x", env={"PATH": self.mkdtemp("empty-bin.")}, argv0=[sys.executable, BS])
        self.assertCode(res, 3)
        self.assertNext(res, "retry once")
        self.assertNoTraceback(res)


class ReviewSetTests(PrCase):
    def test_set(self) -> None:
        report = self.write(os.path.join(self.sandbox, "report.md"), "### Findings\n- High: none\n<details>probes</details>\n")
        self.pr("OPEN", True, f"## Summary\nDid things.\n\n## Review Status: {PH}\n\n## Tail\nkept")
        res = self.review("set", "feat/x", "PASSED", "2 passes", report)
        self.assertEqual((res.code, res.out), (0, "gated:PASSED feat/base"))
        body = self.gh_body().splitlines()
        self.assertIn("**Gate:** PASSED (2 passes)", body)
        self.assertIn("## Review Status", body)
        self.assertNotIn(PH, self.gh_body())
        self.assertIn("<details>probes</details>", body)
        self.assertTrue({"Did things.", "kept"} <= set(body), "rest of the body kept")

        res = self.review("set", "feat/x", "BLOCKED_BY_CI", "2 passes; failing: test, lint")
        self.assertEqual(res.out, "gated:BLOCKED_BY_CI feat/base")
        self.assertEqual(self.gh_body().count("Gate:"), 1)
        self.assertIn("<details>probes</details>", self.gh_body().splitlines(), "report kept on rewrite")
        self.assertCode(self.review("set", "feat/x", "PASSED", "x", report), 2)

        self.pr("OPEN", True, f"## Review Status: {PH}")
        self.assertCode(self.review("set", "feat/x", "PASSED", "1 pass"), 2)
        self.assertCode(self.review("set", "feat/x", "LGTM", "1 pass", report), 2)
        self.pr("OPEN", True, "Opened by hand.")
        res = self.review("set", "feat/x", "PASSED", "1 pass")
        self.assertCode(res, 4)
        self.assertNext(res, "stop and report")
        self.assertEqual(self.gh_calls("pr edit"), 0)
        self.pr("OPEN", True, f"## Review Status: {PH}")
        self.gh_file("pr-edit.rc", "1\n")
        self.assertCode(self.review("set", "feat/x", "PASSED", "1 pass", report), 3)

    def test_set_placeholder_layouts(self) -> None:
        tmp = self.mkdtemp("rs-tmp.")
        prose = self.write(os.path.join(self.sandbox, "prose.md"), "### Findings\n- Mentioned BLOCKED_BY_CI in probe output\n")
        self.pr("OPEN", True, f"## Review Status\n\n{PH}\n")
        res = self.review("set", "feat/x", "PASSED", "1 pass", prose, env={"TMPDIR": tmp})
        self.assertEqual((res.code, res.out), (0, "gated:PASSED feat/base"))
        self.assertEqual(sum(ln.startswith("## Review Status") for ln in self.gh_body().splitlines()), 1)
        self.assertEqual(os.listdir(tmp), [], "no leaked temp files")

        quote = self.write(os.path.join(self.sandbox, "quote.md"), "### Findings\n<details>\n\n```\n**Gate:** BLOCKED_BY_CI (probe)\n```\n</details>\n")
        self.pr("OPEN", True, f"## Review Status: {PH}")
        self.assertEqual(self.review("set", "feat/x", "PASSED", "1 pass", quote).out, "gated:PASSED feat/base")

        report = self.write(os.path.join(self.sandbox, "report.md"), "### Findings\n- none\n")
        self.pr("OPEN", True, f"## Review Status\n\nold notes\n\n## Checklist\n{PH}\n")
        self.review("set", "feat/x", "PASSED", "1 pass", report)
        lines = self.gh_body().splitlines()
        self.assertEqual(sum(ln.startswith("## Review Status") for ln in lines), 2)
        self.assertIn("## Review Status", lines[lines.index("## Checklist") :], "new heading follows the other heading")


class ReviewRecordTests(PrCase):
    def values(self, res) -> tuple[str, str, str, list[str]]:
        return (res.field("FIX_USED"), res.field("FIX_SHAS"), res.field("PASSES"), res.fields("ACCEPTED", " "))

    def test_record_and_get(self) -> None:
        bug_a = "Bug A: `x --> y` fails"
        self.pr("OPEN", True, f"## Summary\nDid things.\n\n## Review Status: {PH}")
        res = self.review("get", "feat/x")
        self.assertEqual((res.code, res.out), (0, "FIX_USED=false\nFIX_SHAS=none\nPASSES=none\nACCEPTED none"))

        res = self.review("record", "feat/x", "--pass", "Pass 1", "--accept", bug_a, "--accept", "eslint.config.js: no-console")
        self.assertCode(res, 0)
        self.assertEqual(self.values(res), ("false", "none", "Pass 1", [bug_a, "eslint.config.js: no-console"]))
        self.assertNotIn("x --> y", self.gh_body(), "raw --> escaped inside the HTML comment")
        self.assertEqual(self.review("feat/x").out, "in-review feat/base")

        # Recording --fix-sha marks fix-used even when no commit subject says so; --accept dedupes.
        res = self.review("record", "feat/x", "--fix-sha", "abc1234", "--pass", "Fix", "--accept", bug_a, "--accept", "Bug B: second")
        self.assertEqual(self.values(res), ("true", "abc1234", "Pass 1, Fix", [bug_a, "eslint.config.js: no-console", "Bug B: second"]))
        self.assertEqual(self.review("feat/x").out, "fix-used feat/base")

        report = self.write(os.path.join(self.sandbox, "report.md"), "### Findings\n<details>probes</details>\n")
        self.assertEqual(self.review("set", "feat/x", "PASSED", "Pass 1, Fix, Pass 2", report).out, "gated:PASSED feat/base")
        res = self.review("get", "feat/x")
        self.assertEqual((res.field("FIX_SHAS"), len(res.fields("ACCEPTED", " "))), ("abc1234", 3), "state block kept by set")

        res = self.review("record", "feat/x", "--fix-sha", "def5678", "--pass", "Fix 2", "--pass", "Pass 3")
        self.assertEqual(res.field("FIX_SHAS"), "abc1234,def5678")
        body = self.gh_body()
        self.assertIn("**Gate:** PASSED (Pass 1, Fix, Pass 2)", body.splitlines())
        self.assertIn("<details>probes</details>", body.splitlines())
        self.assertTrue(body.endswith("\n") and not body.endswith("\n\n"), "single trailing newline")

    def test_legacy_keys_become_accepted(self) -> None:
        legacy = {"fix_used": True, "fix_shas": ["abc1234"], "passes": ["Pass 1"], "deferred": ["Bug A"], "gate_changes_kept": ["biome.json: rule"]}
        self.pr("OPEN", True, f"## Review Status: {PH}\n\n<!-- bs-review-state:v1\n{json.dumps(legacy)}\n-->\n")
        res = self.review("get", "feat/x")
        self.assertEqual(self.values(res), ("true", "abc1234", "Pass 1", ["Bug A", "biome.json: rule"]))
        self.review("record", "feat/x", "--accept", "Bug A")
        self.assertNotIn("deferred", self.gh_body(), "rewritten with the accepted key only")
        self.assertEqual(self.values(self.review("get", "feat/x"))[3], ["Bug A", "biome.json: rule"])

    def test_corrupted_state_blocks(self) -> None:
        for block, calls in (
            ("<!-- bs-review-state:v1\n{not-json\n-->", (("feat/x",), ("get", "feat/x"), ("record", "feat/x", "--fix-used"))),
            ('<!-- bs-review-state:v1\n{"fix_used":true}', (("feat/x",), ("get", "feat/x"), ("record", "feat/x", "--fix-used"))),
            ('<!-- bs-review-state:v1 {"fix_used":true} -->', (("get", "feat/x"),)),
            ('<!-- bs-review-state:v1\n{"fix_used":"false"}\n-->', (("feat/x",), ("get", "feat/x"), ("record", "feat/x", "--pass", "Pass 1"))),
        ):
            for args in calls:
                with self.subTest(block=block, args=args):
                    self.pr("OPEN", True, f"## Review Status: {PH}\n\n{block}\n")
                    res = self.review(*args)
                    self.assertCode(res, 4)
                    self.assertNext(res, "stop and report")

    def test_usage(self) -> None:
        self.pr("OPEN", True, f"## Review Status: {PH}")
        for args in (("record", "feat/x"), ("record", "feat/x", "--bogus"), ("record", "feat/x", "--accept", ""), ("get",)):
            self.assertCode(self.review(*args), 2)


class PrCiTests(PrCase):
    def setUp(self) -> None:
        super().setUp()
        self.commit_file(self.r, ".github/workflows/ci.yml", "name: CI\n", "ci")

    def ci(self, *args: str, cwd: str = ""):
        return self.run_bs(cwd or self.r, "pr", "ci", *args)

    def no_checks(self, name: str = "pr-checks") -> None:
        self.gh_file(f"{name}.out", "no checks reported on the 'feat/x' branch\n")
        self.gh_file(f"{name}.rc", "1\n")

    def watches(self) -> int:
        return self.gh_calls("pr checks feat/x --watch")

    def test_results(self) -> None:
        self.assertEqual(self.ci("feat/x").out, "pass")
        self.assertEqual(self.gh_calls("pr checks feat/x --watch --fail-fast"), 1)

        self.gh_reset()
        self.gh_file("pr-checks.rc", "1\n")
        self.gh_json("pr-checks.json", [{"name": "test", "bucket": "fail"}, {"name": "lint", "bucket": "pass"}, {"name": "e2e", "bucket": "cancel"}])
        self.assertEqual(self.ci("feat/x").out, "fail test,e2e")

        self.gh_reset()
        self.no_checks()
        self.assertEqual((self.ci("feat/x").out, self.watches()), ("none-configured", 4), "1 call + BS_PR_CI_POLL_LIMIT retries")

        self.gh_reset()
        self.no_checks("pr-checks.1")
        self.no_checks("pr-checks.2")
        self.gh_file("pr-checks.3.rc", "1\n")
        self.gh_json("pr-checks.json", [{"name": "test", "bucket": "fail"}])
        self.assertEqual((self.ci("feat/x").out, self.watches()), ("fail test", 3), "checks register on retry 2")

        for checks, want in (
            ([{"name": "test", "bucket": "skipping"}, {"name": "publish", "bucket": "skipping"}], "skipped"),
            ([{"name": "test", "bucket": "pass"}, {"name": "publish", "bucket": "skipping"}], "pass"),
        ):
            self.gh_reset()
            self.gh_json("pr-checks.json", checks)
            self.assertEqual(self.ci("feat/x").out, want)

        for mergeable, want, watches in (("CONFLICTING", "conflict", 1), ("UNKNOWN", "none-configured", 4)):
            self.gh_reset()
            self.no_checks()
            self.gh_json("pr-view.json", {"mergeable": mergeable})
            self.assertEqual((self.ci("feat/x").out, self.watches()), (want, watches), mergeable)

    def test_gh_errors(self) -> None:
        self.gh_file("pr-checks.out", 'no pull requests found for branch "feat/x"\n')
        self.gh_file("pr-checks.rc", "1\n")
        res = self.ci("feat/x")
        self.assertCode(res, 3)
        self.assertNext(res, "BLOCKED_BY_CI")
        self.assertEqual(self.watches(), 1, "no PR: no retries")

        self.gh_reset()
        self.gh_file("pr-checks.1.out", "GraphQL: Something went wrong while executing your query.\n")
        self.gh_file("pr-checks.1.rc", "1\n")
        self.assertEqual((self.ci("feat/x").out, self.watches()), ("pass", 2), "transient error retried once")

        self.gh_reset()
        self.gh_file("pr-checks.out", "HTTP 502: bad gateway\n")
        self.gh_file("pr-checks.rc", "1\n")
        res = self.ci("feat/x")
        self.assertCode(res, 3)
        self.assertNext(res, "BLOCKED_BY_CI")
        self.assertEqual(self.watches(), 4)
        self.assertIn("HTTP 502", res.err)

    def test_no_workflows_and_usage(self) -> None:
        r = self.new_repo()
        self.no_checks()
        self.assertEqual((self.ci("feat/x", cwd=r).out, self.gh_calls("pr checks")), ("none-configured", 1))
        self.assertCode(self.ci(), 2)


class ReviewCiTests(PrCase):
    GATED = "## Review Status\n\n**Gate:** PASSED (Pass 1)\n\nreport"

    def setUp(self) -> None:
        super().setUp()
        self.commit_file(self.r, ".github/workflows/ci.yml", "name: CI\n", "ci")

    def gated(self, mergeable: str = "MERGEABLE") -> None:
        self.pr("OPEN", True, self.GATED, mergeable=mergeable)

    def status(self, *passes: str, cwd: str = ""):
        res = self.review("ci", "feat/x", *passes, cwd=cwd)
        return res, (res.out.splitlines() or [""])[0]

    def test_outcomes(self) -> None:
        self.gated()
        res, status = self.status("Pass 1")
        self.assertEqual((res.code, status), (0, "PASSED pass"))
        self.assertEqual(self.gate_line(), "**Gate:** PASSED (Pass 1; CI: pass)")
        self.assertEqual(self.gh_calls("pr ready feat/x"), 1)
        self.assertIn("next: return the PR URL with REVIEW_STATUS=PASSED", res.out)

        self.gated()
        self.gh_json("pr-checks.json", [{"name": "test", "bucket": "skipping"}])
        res, status = self.status("Pass 1")
        self.assertEqual(status, "PASSED skipped")
        self.assertEqual(self.gate_line(), "**Gate:** PASSED (Pass 1; CI: skipped, no check ran)")
        self.assertIn("next: tell the user CI did not test this PR", res.out)

        self.gated()
        self.gh_file("pr-checks.rc", "1\n")
        self.gh_json("pr-checks.json", [{"name": "test", "bucket": "fail"}, {"name": "lint", "bucket": "pass"}])
        res, status = self.status("Pass 1, Fix, Pass 2")
        self.assertEqual(status, "BLOCKED_BY_CI fail test")
        self.assertEqual(self.gate_line(), "**Gate:** BLOCKED_BY_CI (Pass 1, Fix, Pass 2; failing: test)")
        self.assertEqual(self.gh_calls("pr ready"), 0)
        self.assertIn("next: leave the PR in Draft", res.out)

        self.gated("CONFLICTING")
        self.gh_file("pr-checks.out", "no checks reported on the 'feat/x' branch\n")
        self.gh_file("pr-checks.rc", "1\n")
        self.assertEqual(self.status("Pass 1")[1], "BLOCKED_BY_CI conflict")
        self.assertEqual(self.gate_line(), "**Gate:** BLOCKED_BY_CI (Pass 1; merge conflict with feat/base)")

        self.gated()
        self.gh_file("pr-checks.out", "no checks reported on the 'feat/x' branch\n")
        self.gh_file("pr-checks.rc", "1\n")
        self.assertEqual(self.status("Pass 1", cwd=self.new_repo())[1], "PASSED none-configured")
        self.assertEqual(self.gate_line(), "**Gate:** PASSED (Pass 1; CI: none configured)")

        self.gated()
        self.gh_file("pr-checks.out", "HTTP 502: bad gateway\n")
        self.gh_file("pr-checks.rc", "1\n")
        res, status = self.status("Pass 1")
        self.assertEqual((res.code, status), (0, "BLOCKED_BY_CI error"))
        self.assertIn("CI wait failed: HTTP 502", self.gh_body())
        self.assertFalse(any(ln.startswith("next: ") for ln in res.err.splitlines()), "bs pr ci's next line not passed through")

        self.pr("OPEN", True, "## Review Status\n\n**Gate:** BLOCKED_BY_CI (Pass 1; failing: test)\n\nreport")
        self.assertEqual(self.status("Pass 1")[1], "PASSED pass", "retry after BLOCKED_BY_CI")
        self.assertEqual(self.gh_calls("pr ready feat/x"), 1)

    def test_not_run(self) -> None:
        self.pr("OPEN", True, "## Review Status\n\n**Gate:** BLOCKED_BY_DEFECTS (Pass 1, Fix, Pass 2)\n\nreport")
        res, status = self.status("Pass 1, Fix, Pass 2")
        self.assertEqual((res.code, status), (0, "BLOCKED_BY_DEFECTS not-run"))
        self.assertEqual(self.gate_line(), "**Gate:** BLOCKED_BY_DEFECTS (Pass 1, Fix, Pass 2)")
        self.assertEqual((self.gh_calls("pr checks"), self.gh_calls("pr ready")), (0, 0))
        self.assertRegex(res.out, r"(?m)^next: leave the PR in Draft.*REVIEW_STATUS=BLOCKED_BY_DEFECTS")

        self.pr("OPEN", True, f"## Review Status: {PH}\n")
        res, _ = self.status("Pass 1")
        self.assertCode(res, 2)
        self.assertNext(res, "fix the call")
        self.assertEqual((self.gh_calls("pr checks"), self.gh_calls("pr ready")), (0, 0))

    def test_errors(self) -> None:
        self.gated()
        self.gh_file("pr-ready.rc", "1\n")
        res, _ = self.status("Pass 1")
        self.assertCode(res, 3)
        self.assertNext(res, "retry once")
        self.gh_reset()
        self.gh_file("pr-view.err", 'no pull requests found for branch "feat/x"\n')
        self.assertCode(self.status("Pass 1")[0], 3)
        res, _ = self.status()
        self.assertCode(res, 2)
        self.assertNext(res, "fix the call")

        self.gated()
        res = self.run_bs(self.r, "review", "ci", "feat/x", "Pass 1", env={"PATH": self.bin_without_gh()}, argv0=[sys.executable, BS])
        self.assertCode(res, 3)
        self.assertNoTraceback(res)


class ReviewCheckTests(BsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.r = self.new_repo(branch="feat/check-rev")

    def reply(self, text: str) -> str:
        return self.write(os.path.join(self.mkdtemp("reply."), "reply.md"), text)

    def check(self, text: str, *args: str, passno: int = 1):
        return self.run_bs(self.r, "review", "check", "--pass", str(passno), *args, self.reply(text))

    def counts(self, res, *keys: str) -> dict[str, str]:
        return {k: res.field(k) for k in keys}

    def test_pass1(self) -> None:
        res = self.check(
            "### Blocking\n- None\n\n### Follow-up\n- `src/other.go:b`: panics on empty input. Repro: `b(\"\")` -> panic, want err.\n\n"
            "### Nit\n- Rename helper `x` for clarity.\n\n### Probes\n- `go test ./...` -> ok\n\nLGTM\n"
        )
        self.assertCode(res, 0)
        self.assertEqual(
            self.counts(res, "SUMMARY", "LGTM", "BLOCKING", "FOLLOW_UP", "NIT"),
            {"SUMMARY": "clean", "LGTM": "true", "BLOCKING": "0", "FOLLOW_UP": "1", "NIT": "1"},
        )
        self.assertRegex(res.out, r"(?m)^FOLLOW_UP: `src/other.go:b`: panics")

        fix = "### Blocking\n- Crash on nil input in `parse`. Repro: `parse(nil)` -> panic, want err.\n\n### Follow-up\nNone\n\n### Nit\nNone\n\n### Probes\n- probe -> reproduced\n"
        res = self.check(fix)
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "YOUR_CALL", "LGTM"), {"SUMMARY": "needs-fix", "BLOCKING": "1", "YOUR_CALL": "0", "LGTM": "false"})
        self.assertRegex(res.out, r"(?m)^BLOCKING: Crash on nil input")

        decide = (
            "### Blocking\n- Crash on nil input.\n"
            '- Returns 1 where the plan says 0 (your call: plan design: "return 0").\n'
            "- Relaxed lint rule (your call: gate change: biome.json: disables noUnused).\n\n"
            "### Follow-up\n- None\n\n### Nit\n- None\n\n### Probes\n- probe -> reproduced\n"
        )
        res = self.check(decide)
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "YOUR_CALL"), {"SUMMARY": "needs-decision", "BLOCKING": "3", "YOUR_CALL": "2"})
        self.assertEqual(len(res.fields("YOUR_CALL", ": ")), 2)
        self.assertEqual(res.fields("BLOCKING", ": "), ["Crash on nil input."], "your-call items are listed once, as YOUR_CALL")

        # Accepting both your-call items leaves a plain fix; accepting everything is clean.
        res = self.check(decide, "--accept", "Returns 1 where the plan says 0", "--accept", "relaxed LINT rule")
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "YOUR_CALL", "ACCEPTED"), {"SUMMARY": "needs-fix", "BLOCKING": "1", "YOUR_CALL": "0", "ACCEPTED": "2"})
        self.assertEqual(len(res.fields("ACCEPTED", ": ")), 2)
        res = self.check(decide, "--accept", "Returns 1", "--accept", "Relaxed lint", "--accept", "Crash on nil input")
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "ACCEPTED"), {"SUMMARY": "clean", "BLOCKING": "0", "ACCEPTED": "3"})
        res = self.check(fix, "--accept", "  ")
        self.assertEqual(res.field("SUMMARY"), "needs-fix", "a blank --accept matches nothing")

        res = self.check("### Blocking\n- None\n\n### Nit\n- None\n")
        self.assertCode(res, 4)
        self.assertNext(res, "t3_thread_read")
        self.assertIn("Follow-up, Probes", res.err)

        # Formatted None, rules, case-insensitive headings, 2-space bullets with continuation lines.
        res = self.check(
            "### blocking:\n*None*\n\n---\n\n### Follow-up\n- **None.**\n\n### NIT\n  - Rename helper `x` for clarity.\n    Not a behavioural issue.\n\n"
            "### Probes\n- `go test ./...` -> ok\n\n**LGTM**\n"
        )
        self.assertEqual(self.counts(res, "SUMMARY", "LGTM", "BLOCKING", "FOLLOW_UP", "NIT"), {"SUMMARY": "clean", "LGTM": "true", "BLOCKING": "0", "FOLLOW_UP": "0", "NIT": "1"})

        # A heading inside a fenced block is not a section.
        res = self.check("### Blocking\nNone\n\n### Follow-up\n```\n### Nit\n```\n\n### Probes\n- ok\n")
        self.assertCode(res, 4)

    def test_pass2(self) -> None:
        res = self.check("### Resolved\n- Crash fixed.\n\n### Blocking\n- Partial fix on nested input.\n\n### Probes\n- probe -> failed\n\nLGTM\n", passno=2)
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING"), {"SUMMARY": "blocked", "BLOCKING": "1"}, "blocked despite trailing LGTM")
        ok = "### Resolved\n- Crash fixed.\n\n### Blocking\n- None\n\n### Probes\n- probe -> ok\n\n### Follow-up\n- Empty map panics in old code.\n\nLGTM\n"
        res = self.check(ok, passno=2)
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "FOLLOW_UP"), {"SUMMARY": "clean", "BLOCKING": "0", "FOLLOW_UP": "1"})
        # Pass 2+ never asks: a your-call item still blocks unless the user already accepted it.
        tagged = '### Resolved\n- None\n\n### Blocking\n- Spec quirk (your call: plan design: "keep quirk").\n\n### Probes\n- probe -> failed\n'
        self.assertEqual(self.check(tagged, passno=3).field("SUMMARY"), "blocked")
        self.assertEqual(self.check(tagged, "--accept", "Spec quirk", passno=3).field("SUMMARY"), "clean")
        # Accepting is one-way: a short item inside a longer accepted text is a different finding and still blocks.
        short = "### Resolved\n- x\n\n### Blocking\n- Docs: wrong flag\n\n### Probes\n- ok\n"
        res = self.check(short, "--accept", "Docs: wrong flag name in README (your call: plan design: keep it)", passno=2)
        self.assertEqual(self.counts(res, "SUMMARY", "BLOCKING", "ACCEPTED"), {"SUMMARY": "blocked", "BLOCKING": "1", "ACCEPTED": "0"})
        res = self.check("### Blocking\n- None\n\n### Follow-up\nNone\n\n### Nit\nNone\n\n### Probes\n- ok\n", passno=2)
        self.assertCode(res, 4)
        self.assertIn("Resolved", res.err)

    def test_errors(self) -> None:
        clean = "### Blocking\n- None\n\n### Follow-up\nNone\n\n### Nit\nNone\n\n### Probes\n- ok\n"
        path = self.reply(clean)
        for args in (("--pass", "0", path), ("--pass", "x", path), ("--pass", "1"), ("--pass", "1", "--base", "origin/main", path), ("--pass", "1", os.path.join(self.sandbox, "nope.md"))):
            with self.subTest(args=args):
                res = self.run_bs(self.r, "review", "check", *args)
                self.assertCode(res, 2)
                self.assertNext(res, "fix the call")
                self.assertNoTraceback(res)


class ReviewFollowupsTests(BsTestCase):
    def followups(self, r: str, *args: str):
        return self.run_bs(r, "review", "followups", *args, check_tree=False)

    def test_followups(self) -> None:
        r = self.new_repo(branch="feat/f")
        one = self.write(os.path.join(self.sandbox, "one.md"), "### Blocking\nNone\n\n### Follow-up\n- Old parser drops tabs.\n- `b()` panics on empty.\n\n### Nit\nNone\n")
        two = self.write(os.path.join(self.sandbox, "two.md"), "### Resolved\n- x\n\n### Blocking\nNone\n\n### Follow-up\n- old parser   drops TABS.\n- Retry has no cap.\n")
        res = self.followups(r, "feat/f", one, two)
        self.assertCode(res, 0)
        self.assertEqual(res.field("FOLLOW_UPS_ADDED"), "3", "the case/space variant is the same item")
        ledger = os.path.join(r, "plans", "follow-ups.md")
        self.assertEqual(self.read(ledger), "# Follow-ups\n- Old parser drops tabs. (feat/f)\n- `b()` panics on empty. (feat/f)\n- Retry has no cap. (feat/f)\n")
        res = self.followups(r, "feat/g", two)
        self.assertEqual((res.code, res.out), (0, "FOLLOW_UPS_ADDED=0"), "already recorded")

        self.write(ledger, "# Follow-ups\n\nKept by hand.")
        none = self.write(os.path.join(self.sandbox, "none.md"), "### Blocking\nNone\n\n### Follow-up\n- New thing.\n")
        self.followups(r, "feat/h", none)
        self.assertEqual(self.read(ledger), "# Follow-ups\n\nKept by hand.\n- New thing. (feat/h)\n")

        # Duplicates are exact entries (with or without the branch suffix), never a substring of a longer entry.
        self.write(ledger, "# Follow-ups\n- **Parser:** Empty map panics in old code when nested deeper. Repro: `p({})` (feat/a)\n- Retry has no cap.\n")
        sub = self.write(os.path.join(self.sandbox, "sub.md"), "### Follow-up\n- Empty map panics in old code\n- retry has NO cap.\n")
        res = self.followups(r, "feat/b", sub)
        self.assertEqual(res.fields("ADDED", ": "), ["Empty map panics in old code"])

        for args in (("feat/f",), ("--x", one), ("feat/f", "--y"), ("feat/f", os.path.join(self.sandbox, "missing.md"))):
            with self.subTest(args=args):
                self.assertCode(self.followups(r, *args), 2)


if __name__ == "__main__":
    unittest.main()
