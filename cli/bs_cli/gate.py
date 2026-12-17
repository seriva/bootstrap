"""Quality-gate command runner (`bs gate run`)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

from bs_cli.util import BsError, print_json, run_git

_GATE_USAGE = """\
Usage: bs gate run [--] <command> [args...]
       bs gate run -c "<shell-command>"
Runs one gate command, writing all output to a unique temp log file.
Prints "exit=<rc> secs=<S> log=<path>" on stdout. On failure, prints the last 80 lines of the
log to stderr and exits with the command's exit code.
Refuses to run while .probes/ exists in the repo root (linters would walk it).
Exit: <command exit code> (0 green), or 2 on usage error or leftover .probes/.
On a refusal, the last stderr line is "next: <action>" for the caller."""

_GATE_NEXT = "fix the call (bs gate run -- <cmd...> or bs gate run -c '<cmd>'), then retry"


def cmd_gate(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] != "run":
        raise BsError(2, _GATE_USAGE, _GATE_NEXT)
    rest = args[1:]
    if not rest:
        raise BsError(2, _GATE_USAGE, _GATE_NEXT)

    use_shell = False
    shell_cmd = ""
    cmd_args: list[str] = []

    if rest[0] in ("-h", "--help"):
        raise BsError(2, _GATE_USAGE, _GATE_NEXT)
    elif rest[0] == "-c":
        if len(rest) != 2 or not rest[1]:
            raise BsError(2, _GATE_USAGE, _GATE_NEXT)
        use_shell = True
        shell_cmd = rest[1]
    elif rest[0] == "--":
        cmd_args = rest[1:]
        if not cmd_args:
            raise BsError(2, _GATE_USAGE, _GATE_NEXT)
    elif rest[0].startswith("-"):
        raise BsError(2, _GATE_USAGE, _GATE_NEXT)
    else:
        cmd_args = rest

    try:
        top = run_git(["rev-parse", "--show-toplevel"]).stdout.strip()
    except BsError:
        top = ""  # no git: nothing to check
    if top and os.path.lexists(os.path.join(top, ".probes")):
        raise BsError(2, "bs gate run: leftover .probes/ in repo root (nothing run)", "remove .probes/ (rm -rf .probes), then retry")

    fd, log_path = tempfile.mkstemp(prefix="bs-gate.")
    start = int(time.time())
    rc = 0
    try:
        with os.fdopen(fd, "wb") as log_f:
            try:
                proc = subprocess.run(
                    ["bash", "-c", shell_cmd] if use_shell else cmd_args,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                )
                rc = proc.returncode
            except OSError as exc:
                log_f.write(f"bs gate run: failed to execute command: {exc}\n".encode("utf-8"))
                rc = 127
        secs = int(time.time()) - start
        if rc != 0 and os.path.getsize(log_path) > 0:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-80:]
            if tail:
                sys.stderr.write("".join(tail))
                if not tail[-1].endswith("\n"):
                    sys.stderr.write("\n")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"exit={rc} secs={secs}\n")
    except Exception:
        raise

    if json_mode:
        print_json({"exit": rc, "secs": secs, "log": log_path})
    else:
        print(f"exit={rc} secs={secs} log={log_path}")
    return rc
