"""Shared utilities: error contract, git/gh wrappers, config/path loaders, output formatting."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any, NoReturn

CLI_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

PROVIDERS = ("claude", "agy", "codex", "pi")


class BsError(Exception):
    """Controlled CLI error that prints a message and a final `next:` line without a traceback."""

    def __init__(self, code: int, message: str = "", next_action: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_action = next_action


def fail(code: int, message: str = "", next_action: str = "") -> None:
    """Raise a controlled BsError."""
    raise BsError(code, message, next_action)


class BsParser(argparse.ArgumentParser):
    """argparse under the bs error contract: a bad call or -h/--help raises BsError(2) with the command's usage.

    The token after an option that takes a value is always its value, even when it starts with "-"
    (e.g. `--accept "-1 off-by-one"`). A bare "--" is a bad call unless `parse(..., dashdash=True)`,
    which stops there and returns what follows it.
    With `prefix`, the error names the problem ("<prefix>: unrecognized arguments: -x") above the usage.
    """

    def __init__(self, usage: str, next_action: str, prefix: str = "") -> None:
        super().__init__(add_help=False, allow_abbrev=False, exit_on_error=False)
        self.bs_usage = usage
        self.bs_next = next_action
        self.bs_prefix = prefix
        self._takes_value: set[str] = set()

    def add_argument(self, *args: Any, **kwargs: Any) -> argparse.Action:
        action = super().add_argument(*args, **kwargs)
        if action.option_strings and action.nargs != 0:
            self._takes_value.update(action.option_strings)
        return action

    def error(self, message: str) -> NoReturn:  # argparse routes every bad call here
        detail = f"{self.bs_prefix}: {message}\n" if self.bs_prefix and message else ""
        raise BsError(2, detail + self.bs_usage, self.bs_next)

    def parse(self, args: list[str], dashdash: bool = False) -> tuple[argparse.Namespace, list[str]]:
        """Parse `args`; with `dashdash`, only those before "--", also returning the ones after it ([] when absent)."""
        tokens: list[str] = []
        after: list[str] = []
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                if not dashdash:
                    self.error("unexpected --")
                after = args[i + 1 :]
                break
            if tok in ("-h", "--help"):
                self.error("")
            if tok in self._takes_value and i + 1 < len(args):
                value = args[i + 1]
                if tok.startswith("--"):
                    tokens.append(f"{tok}={value}")
                elif value:
                    tokens.append(tok + value)  # -mVALUE: argparse would keep the "=" of -m=VALUE
                else:
                    tokens += [tok, value]
                i += 2
                continue
            tokens.append(tok)
            i += 1
        try:
            ns = self.parse_args(tokens)
        except argparse.ArgumentError as exc:
            self.error(str(exc))
        return ns, after


def run_cmd(
    args: list[str],
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    """Run a subprocess, capturing stdout and stderr."""
    merged_env = None
    if env is not None:
        merged_env = os.environ.copy()
        merged_env.update(env)
    if text:
        return subprocess.run(
            args,
            cwd=cwd,
            env=merged_env,
            input=input_bytes.decode("utf-8", errors="replace") if input_bytes is not None else None,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
    return subprocess.run(
        args,
        cwd=cwd,
        env=merged_env,
        input=input_bytes,
        capture_output=True,
    )


def run_git(
    args: list[str],
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    text: bool = True,
    missing_code: int = 2,
    missing_next: str = "fix the call (ensure git is installed on PATH), then retry",
) -> subprocess.CompletedProcess[Any]:
    """Run a git command, turning missing git binary into a controlled BsError."""
    try:
        return run_cmd(["git", *args], cwd=cwd, env=env, input_bytes=input_bytes, text=text)
    except OSError as exc:
        raise BsError(missing_code, f"failed to run git: {exc}", missing_next) from exc


def run_gh(
    args: list[str],
    cwd: str | None = None,
    missing_code: int = 3,
    missing_next: str = "gh failed (error above): retry once; if it fails again, stop and report the error",
) -> subprocess.CompletedProcess[str]:
    """Run a gh command, turning missing gh binary into a controlled BsError."""
    try:
        return run_cmd(["gh", *args], cwd=cwd, text=True)
    except OSError as exc:
        raise BsError(missing_code, f"failed to run gh: {exc}", missing_next) from exc


def repo_root(
    cwd: str | None = None,
    prefix: str = "bs",
    next_action: str = "fix the call as the error or usage above says (run it inside the target repo), then retry",
) -> str:
    """Return physical or git-reported top-level repo path, or raise BsError(2)."""
    chk = run_git(["rev-parse", "--is-inside-work-tree"], cwd=cwd)
    if chk.returncode != 0:
        raise BsError(2, f"{prefix}: not inside a git work tree", next_action)
    top = run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    if top.returncode != 0 or not top.stdout.strip():
        raise BsError(2, f"{prefix}: failed to locate git repository root", next_action)
    return top.stdout.strip()


def has_ref(ref: str, cwd: str, kind: str = "commit") -> bool:
    """Check if `<ref>^{<kind>}` resolves in git."""
    suffix = f"^{{{kind}}}" if kind else ""
    res = run_git(["rev-parse", "-q", "--verify", f"{ref}{suffix}"], cwd=cwd)
    return res.returncode == 0


def _parse_env_file(path: str, target: dict[str, str]) -> None:
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if not m:
                continue
            key, val = m.group(1), m.group(2).strip()
            if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                val = val[1:-1]
            target[key] = val


def bs_home() -> str:
    """Single bootstrap root directory: ${BS_HOME:-~/.bootstrap}, normalized to an absolute path."""
    raw = (os.environ.get("BS_HOME") or "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".bootstrap"))


def user_models_env() -> str:
    """The user's own model settings, read on every run: ${BS_HOME:-~/.bootstrap}/models.env."""
    return os.path.join(bs_home(), "models.env")


def load_models() -> tuple[dict[str, str], dict[str, str]]:
    """The user's model settings (their models.env, then $BS_MODELS_ENV; later wins) and, per key, its file."""
    files = [user_models_env()] if os.path.isfile(user_models_env()) else []
    override = os.environ.get("BS_MODELS_ENV", "")
    if override:
        if not os.path.isfile(override):
            raise BsError(2, f"bs: BS_MODELS_ENV not found: {override}", "fix BS_MODELS_ENV path and retry")
        files.append(override)
    models: dict[str, str] = {}
    sources: dict[str, str] = {}
    for path in files:
        layer: dict[str, str] = {}
        _parse_env_file(path, layer)
        models.update(layer)
        sources.update(dict.fromkeys(layer, path))
    return models, sources


def load_paths() -> dict[str, Any]:
    """Load installed doc/skill/flow/role paths from paths.json, or fall back to source repo layout."""
    workflows_dir = os.path.join(os.path.dirname(CLI_DIR), "workflows")
    env_flows = os.environ.get("BS_FLOWS_DIR", "")
    env_roles = os.environ.get("BS_ROLES_DIR", "")
    paths_json = os.path.join(CLI_DIR, "paths.json")
    if os.path.isfile(paths_json):
        with open(paths_json, "r", encoding="utf-8") as f:
            data = json.load(f)
        share_dir = data.get("share_dir", os.path.dirname(CLI_DIR))
        if env_flows:
            data["flows_dir"] = env_flows
        elif "flows_dir" not in data:
            data["flows_dir"] = os.path.join(share_dir, "flows")
        if env_roles:
            data["roles_dir"] = env_roles
        elif "roles_dir" not in data:
            data["roles_dir"] = os.path.join(share_dir, "roles")
        data.setdefault("scaffold_dir", os.path.join(share_dir, "scaffold"))
        data.setdefault("source", "")
        return data

    shared_dir = os.path.join(workflows_dir, "shared")
    roles_dir = env_roles or os.path.join(workflows_dir, "roles")
    skills_dir = os.path.join(workflows_dir, "skills")
    flows_dir = env_flows or os.path.join(workflows_dir, "flows")
    docs: dict[str, str] = {}
    for directory in (shared_dir, roles_dir):
        if os.path.isdir(directory):
            for name in sorted(os.listdir(directory)):
                if name.endswith(".md"):
                    docs[name[:-3]] = os.path.join(directory, name)
    skills: dict[str, str] = {}
    if os.path.isdir(skills_dir):
        for name in sorted(os.listdir(skills_dir)):
            skill_md = os.path.join(skills_dir, name, "SKILL.md")
            if os.path.isfile(skill_md):
                skills[name] = skill_md
    source = os.path.dirname(workflows_dir)
    return {
        "cli": os.path.join(CLI_DIR, "bs"),
        "source": source,
        "scaffold_dir": os.path.join(source, "scaffold"),
        "share_dir": shared_dir,
        "flows_dir": flows_dir,
        "roles_dir": roles_dir,
        "docs": docs,
        "skills": skills,
        "hosts": {},
    }


def strip_md_wrappers(text: str) -> str:
    """Strip surrounding whitespace and paired/outer markdown emphasis/backticks."""
    return re.sub(r"^[*_`]+|[*_`]+$", "", text.strip()).strip()


def print_json(payload: Any) -> None:
    """Print JSON payload to stdout with trailing newline."""
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
