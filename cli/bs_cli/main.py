"""Top-level CLI dispatcher and uniform error/`next:` handler."""

from __future__ import annotations

import sys

from bs_cli.engine import cmd_next
from bs_cli.gate import cmd_gate
from bs_cli.install import cmd_install
from bs_cli.git_ops import cmd_branch, cmd_commit, cmd_diff, cmd_tree, cmd_worktree
from bs_cli.plan import cmd_plan
from bs_cli.pr import cmd_pr
from bs_cli.prompts import cmd_prompt
from bs_cli.review import cmd_review
from bs_cli.roles import cmd_models, cmd_role
from bs_cli.scaffold import cmd_init, cmd_sync
from bs_cli.schema import cmd_schema
from bs_cli.util import BsError
from bs_cli.verify import cmd_verify

_ROOT_USAGE = """\
Usage: bs [--json] <domain> <args...>
Domains:
  install  Install bs, flows, roles, docs, scaffold, and bs-* skills for every detected AI tool
  init     init <dir> [--type continuous|versioned] [--force]: scaffold a new repository
  sync     sync [--check|--dry-run] [<dir>...]: sync shared rules into bootstrapped repositories
  schema   Inspect, export (text|json|mermaid), or validate workflow schemas
  next     Evaluate live git/plan/PR state and emit the next workflow step
  prompt   Render fresh-context worker prompts for built-in or .bootstrap/roles/ roles
  plan     plan state [active|<plan>] | plan drift <plan> <base> | plan branch <plan>
  review   review state|get|record|set|ci|check
  pr       pr ci <branch> | pr body --summary-file <file> (--plan <plan> | --task "<task>") [...]
  tree     tree hash | dirty | baseline -- <paths...>
  branch   branch create <type>/<task-slug> [--base <branch>] [--local]
  commit   Safe allow-listed commit with hook checks
  worktree worktree add <ref> [<label>] | remove <dir>
  diff     diff target [<target>] | cleanup <workdir> <N>
  verify   verify commits ... | mark-gated|mark-reviewed|mark-final-reviewed|mark-blocked --branch <branch>
  gate     gate run [-- <cmd...> | -c "<cmd>"]
  role     role resolve --host <p> --role <r> [options]
  models   models [--host <p>] [options]: show model settings and the model each role resolves to
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_ROOT_NEXT = "fix the call (run `bs --help` for domains and subcommands), then retry"

_DISPATCH = {
    "tree": cmd_tree,
    "branch": cmd_branch,
    "commit": cmd_commit,
    "worktree": cmd_worktree,
    "diff": cmd_diff,
    "verify": cmd_verify,
    "gate": cmd_gate,
    "role": cmd_role,
    "models": cmd_models,
    "plan": cmd_plan,
    "pr": cmd_pr,
    "review": cmd_review,
    "schema": cmd_schema,
    "next": cmd_next,
    "prompt": cmd_prompt,
    "install": cmd_install,
    "init": cmd_init,
    "sync": cmd_sync,
}


def _extract_json_flag(argv: list[str]) -> tuple[bool, list[str]]:
    """Extract `--json` without touching arguments passed after `--` or inside `gate run` commands."""
    json_mode = False
    out: list[str] = []
    i = 0
    while i < len(argv) and argv[i] == "--json":
        json_mode = True
        i += 1
    if i >= len(argv):
        return json_mode, []

    domain = argv[i]
    out.append(domain)
    rest = argv[i + 1 :]

    if domain == "gate":
        j = 0
        while j < len(rest):
            if rest[j] == "--json":
                json_mode = True
                j += 1
            elif rest[j] == "run" and j == 0:
                out.append("run")
                j += 1
                while j < len(rest) and rest[j] == "--json":
                    json_mode = True
                    j += 1
                out.extend(rest[j:])
                return json_mode, out
            else:
                out.extend(rest[j:])
                return json_mode, out
        return json_mode, out

    stop = False
    for tok in rest:
        if not stop and tok == "--":
            stop = True
            out.append(tok)
        elif not stop and tok == "--json":
            json_mode = True
        else:
            out.append(tok)
    return json_mode, out


def main(argv: list[str] | None = None) -> None:
    raw_args = sys.argv[1:] if argv is None else list(argv)
    try:
        json_mode, args = _extract_json_flag(raw_args)
        if not args or args[0] in ("-h", "--help"):
            raise BsError(2, _ROOT_USAGE, _ROOT_NEXT)
        domain = args[0]
        handler = _DISPATCH.get(domain)
        if handler is None:
            raise BsError(2, f"bs: unknown command: {domain}\n{_ROOT_USAGE}", _ROOT_NEXT)
        rc = handler(args[1:], json_mode=json_mode)
        sys.exit(rc)
    except BsError as exc:
        sys.stdout.flush()  # Keep any report printed before the error above it.
        if exc.message:
            sys.stderr.write(exc.message.rstrip("\n") + "\n")
        if exc.next_action:
            sys.stderr.write(f"next: {exc.next_action}\n")
        sys.exit(exc.code)
    except KeyboardInterrupt:
        sys.stderr.write("bs: interrupted\nnext: re-run the command if needed\n")
        sys.exit(130)
    except Exception as exc:  # pragma: no cover - safety net against raw tracebacks
        sys.stderr.write(f"bs: unexpected error: {exc}\n")
        sys.stderr.write("next: unexpected failure (error above): stop and report the error\n")
        sys.exit(1)
