"""Project scaffolding (`bs init`) and shared-rule sync across sibling repositories (`bs sync`)."""

from __future__ import annotations

import os
import re
import shutil
from typing import Any

from bs_cli.util import BsError, load_paths, print_json, run_git

_INIT_USAGE = """\
Usage: bs init <target_dir> [--type continuous|versioned] [--force]
Scaffolds AGENTS.md, CLAUDE.md, lefthook hooks, CI, .gitignore, and plans/ into <target_dir>
(created if missing) and runs `git init` there when it is not a repository yet.
  -t, --type <type>  Release model: continuous (default) or versioned
  -f, --force        Overwrite scaffold files that already exist in the target"""

_SYNC_USAGE = """\
Usage: bs sync [--check] [--dry-run] [<target_dir>|<path/to/AGENTS.md>]...
Syncs AGENTS.md Part 1, CLAUDE.md, plans/template.md,
lefthook-bootstrap.yml, and the bootstrap-managed .gitignore block from the scaffold into each target.
With no target: the current directory if it has an AGENTS.md, else each direct subdirectory that has one.
  -c, --check    Report drift and exit 1 if any; write nothing
  -n, --dry-run  Report what would change; write nothing"""

_INIT_NEXT = "fix the call (bs init <target_dir> [--type continuous|versioned] [--force]), then retry"
_SYNC_NEXT = "fix the call (bs sync [--check] [--dry-run] [<target_dir>...]), then retry"

PROFILES = {"continuous": "Continuous", "versioned": "Semantic Versioning"}
# Target path in the new repo -> path under scaffold/ ({profile} is the --type value).
INIT_FILES = (
    ("AGENTS.md", "AGENTS.md"),
    ("CLAUDE.md", "CLAUDE.md"),
    ("lefthook.yml", "lefthook.yml"),
    ("lefthook-bootstrap.yml", "lefthook-bootstrap.yml"),
    (".gitignore", ".gitignore"),
    (".github/dependabot.yml", ".github/dependabot.yml"),
    (".github/workflows/ci.yml", ".github/workflows/ci.yml"),
    ("plans/template.md", "plans/template.md"),
    ("plans/follow-ups.md", "plans/follow-ups.md"),
    ("CHANGELOG.md", "templates/{profile}/CHANGELOG.md"),
    ("plans/roadmap.md", "templates/{profile}/roadmap.md"),
)
RELEASE_MODEL_RE = re.compile(r"- \*\*Release Model\*\*: \[.*\]")

PART1_RE = re.compile(r"(# Part 1: Agent Workflow\n[\s\S]*?\n---\n)")
# The end marker may be the last line of a file with no trailing newline.
GITIGNORE_BLOCK_RE = re.compile(r"# >>> bootstrap-managed\n[\s\S]*?# <<< bootstrap-managed(?:\n|\Z)")
# Top-level `extends:` key in lefthook.yml, block list or inline list form.
LEFTHOOK_EXTENDS_RE = re.compile(r"^extends:.*(?:\n[ \t]+-.*)*", re.MULTILINE)
SHARED_HOOKS_REL = "lefthook-bootstrap.yml"
# Files copied verbatim into every target (the bootstrap repo itself only gets Part 1).
SYNCED_FILES = ("CLAUDE.md", SHARED_HOOKS_REL, "plans/template.md")


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _write(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _scaffold_dir() -> str:
    scaffold = load_paths().get("scaffold_dir", "")
    if not scaffold or not os.path.isfile(os.path.join(scaffold, "AGENTS.md")):
        raise BsError(2, f"bs: scaffold not found at {scaffold or '(unset)'}", "re-run ./install.sh from the bootstrap repo, then retry")
    return scaffold


# ---------------------------------------------------------------------------
# bs init
# ---------------------------------------------------------------------------


def init_project(target: str, profile: str, force: bool) -> dict[str, Any]:
    scaffold = _scaffold_dir()
    target = os.path.abspath(target)
    files = [(rel, os.path.join(scaffold, src.format(profile=profile))) for rel, src in INIT_FILES]
    if not force:
        existing = [rel for rel, _ in files if os.path.lexists(os.path.join(target, rel))]
        if existing:
            raise BsError(
                2,
                f"bs init: these files already exist in {target}:\n" + "\n".join(f"  {rel}" for rel in existing),
                "re-run with --force to overwrite them, or pick an empty target",
            )
    for rel, src in files:
        dest = os.path.join(target, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
    if profile == "continuous":
        _write(os.path.join(target, "plans", "archive", ".gitkeep"), "")
    agents = os.path.join(target, "AGENTS.md")
    _write(agents, RELEASE_MODEL_RE.sub(f"- **Release Model**: {PROFILES[profile]}", _read(agents), count=1))
    git_init = not os.path.exists(os.path.join(target, ".git"))
    if git_init:
        res = run_git(["init", "-q"], cwd=target)
        if res.returncode != 0:
            raise BsError(1, res.stderr.strip() or "bs init: git init failed", "fix the git error above, then re-run with --force")
    return {"target": target, "profile": profile, "files": [rel for rel, _ in files], "git_init": git_init}


def cmd_init(args: list[str], json_mode: bool = False) -> int:
    target, profile, force = "", "continuous", False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            raise BsError(2, _INIT_USAGE, _INIT_NEXT)
        if arg in ("-t", "--type"):
            if i + 1 >= len(args):
                raise BsError(2, f"bs init: {arg} needs a value\n{_INIT_USAGE}", _INIT_NEXT)
            profile = args[i + 1]
            i += 2
            continue
        if arg.startswith("--type="):
            profile = arg.split("=", 1)[1]
        elif arg in ("-f", "--force"):
            force = True
        elif arg.startswith("-") or target:
            raise BsError(2, f"bs init: unexpected argument: {arg}\n{_INIT_USAGE}", _INIT_NEXT)
        else:
            target = arg
        i += 1
    if not target:
        raise BsError(2, f"bs init: target directory required\n{_INIT_USAGE}", _INIT_NEXT)
    if profile not in PROFILES:
        raise BsError(2, f"bs init: unknown --type '{profile}' (continuous or versioned)", _INIT_NEXT)

    result = init_project(target, profile, force)
    if json_mode:
        print_json(result)
        return 0
    print(f"Initialized {result['target']} ({profile} profile)")
    print("Next steps:")
    print("  1. Fill in Part 2 of AGENTS.md (Tech Stack & Commands)")
    print("  2. Configure lefthook.yml with format/lint/test commands")
    print("  3. Replace [INSTALL_COMMAND] and the runtime setup in .github/workflows/ci.yml")
    print("  4. Adjust .github/dependabot.yml (remove the npm entry if the project does not use npm)")
    print("  5. Install lefthook and gitleaks (>= 8.19), then run `lefthook install`")
    return 0


# ---------------------------------------------------------------------------
# bs sync
# ---------------------------------------------------------------------------


class _Report:
    """Collects per-target results; `drift` is true when anything differs from the scaffold."""

    def __init__(self, write: bool) -> None:
        self.write = write
        self.drift = False
        self.targets: list[dict[str, Any]] = []

    def start(self, path: str) -> None:
        self.targets.append({"name": os.path.basename(path), "path": path, "items": []})

    def item(self, label: str, state: str, note: str = "") -> None:
        """state: ok | written | would-write | manual (drift a human must fix) | info."""
        if state in ("written", "would-write", "manual"):
            self.drift = True
        self.targets[-1]["items"].append({"label": label, "state": state, "note": note})

    def sync_text(self, label: str, path: str, content: str) -> None:
        if os.path.isfile(path) and _read(path) == content:
            self.item(label, "ok")
        elif self.write:
            _write(path, content)
            self.item(label, "written")
        else:
            self.item(label, "would-write")


def _check_lefthook(rep: _Report, target: str) -> None:
    """The synced shared hooks only run if the project-owned lefthook.yml extends them."""
    path = os.path.join(target, "lefthook.yml")
    if not os.path.isfile(path):
        rep.item("lefthook.yml", "manual", f"missing, so {SHARED_HOOKS_REL} is inactive")
        return
    extends = LEFTHOOK_EXTENDS_RE.search(_read(path))
    if not extends or SHARED_HOOKS_REL not in extends.group(0):
        rep.item("lefthook.yml", "manual", f"does not list {SHARED_HOOKS_REL} under `extends:`")
        return
    rep.item("lefthook.yml", "ok", f"extends {SHARED_HOOKS_REL}")
    # Installed hooks are per-clone state, not repo content: a note, never drift.
    res = run_git(["rev-parse", "--path-format=absolute", "--git-path", "hooks"], cwd=target)
    if res.returncode == 0 and not os.path.isfile(os.path.join(res.stdout.strip(), "commit-msg")):
        rep.item("commit-msg hook", "info", "not installed; run `lefthook install` in this repo")


def _sync_gitignore(rep: _Report, target: str, block: str) -> None:
    """Replace or append the managed block; lines outside the markers are left alone."""
    path = os.path.join(target, ".gitignore")
    existing = _read(path) if os.path.isfile(path) else ""
    match = GITIGNORE_BLOCK_RE.search(existing)
    if match:
        new_text = existing[: match.start()] + block + existing[match.end() :]
    else:
        sep = "" if existing == "" or existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
        new_text = existing + sep + block
    rep.sync_text(".gitignore (managed block)", path, new_text)


def _is_bootstrap_repo(path: str) -> bool:
    """The bootstrap checkout owns the scaffold, so only its own AGENTS.md Part 1 is synced."""
    return os.path.isfile(os.path.join(path, "scaffold", "AGENTS.md")) and os.path.isdir(os.path.join(path, "workflows", "cli", "bs_cli"))


def default_targets(cwd: str) -> list[str]:
    """The repo at cwd if it has an AGENTS.md, else every direct subdirectory that has one."""
    if os.path.isfile(os.path.join(cwd, "AGENTS.md")):
        return [cwd]
    return [
        os.path.join(cwd, entry)
        for entry in sorted(os.listdir(cwd))
        if os.path.isfile(os.path.join(cwd, entry, "AGENTS.md"))
    ]


def sync_targets(targets: list[str], write: bool) -> _Report:
    scaffold = _scaffold_dir()
    part1 = PART1_RE.search(_read(os.path.join(scaffold, "AGENTS.md")))
    if not part1:
        raise BsError(1, f"bs sync: no Part 1 in {scaffold}/AGENTS.md", "restore the Part 1 markers in scaffold/AGENTS.md, then retry")
    synced = {rel: _read(os.path.join(scaffold, rel)) for rel in SYNCED_FILES}
    block_match = GITIGNORE_BLOCK_RE.search(_read(os.path.join(scaffold, ".gitignore")))
    if not block_match:
        raise BsError(1, f"bs sync: no bootstrap-managed block in {scaffold}/.gitignore", "restore the markers in scaffold/.gitignore, then retry")

    rep = _Report(write)
    for target in targets:
        rep.start(target)
        agents = os.path.join(target, "AGENTS.md")
        if not os.path.isfile(agents):
            rep.item("AGENTS.md", "manual", "missing; run `bs init` here first")
            continue
        text = _read(agents)
        current = PART1_RE.search(text)
        if not current:
            # Possibly a repository that never adopted the standard: report it, write nothing into it.
            rep.item("AGENTS.md Part 1", "manual", "'# Part 1: Agent Workflow ... ---' markers not found; nothing else is synced until they exist")
            continue
        if current.group(1) == part1.group(1):
            rep.item("AGENTS.md Part 1", "ok")
        elif write:
            _write(agents, text[: current.start(1)] + part1.group(1) + text[current.end(1) :])
            rep.item("AGENTS.md Part 1", "written")
        else:
            rep.item("AGENTS.md Part 1", "would-write")
        if _is_bootstrap_repo(target):
            continue
        for rel, content in synced.items():
            rep.sync_text(rel, os.path.join(target, rel), content)
        _check_lefthook(rep, target)
        _sync_gitignore(rep, target, block_match.group(0))
    return rep


_STATE_TEXT = {
    "ok": "up to date",
    "written": "UPDATED",
    "would-write": "[WOULD UPDATE]",
    "manual": "[DRIFT] fix manually",
    "info": "note",
}


def cmd_sync(args: list[str], json_mode: bool = False) -> int:
    check = dry_run = False
    targets: list[str] = []
    for arg in args:
        if arg in ("-h", "--help"):
            raise BsError(2, _SYNC_USAGE, _SYNC_NEXT)
        if arg in ("-c", "--check"):
            check = True
        elif arg in ("-n", "--dry-run"):
            dry_run = True
        elif arg.startswith("-"):
            raise BsError(2, f"bs sync: unknown option: {arg}\n{_SYNC_USAGE}", _SYNC_NEXT)
        elif os.path.isdir(arg):
            targets.append(os.path.abspath(arg))
        elif os.path.isfile(arg) and os.path.basename(arg) == "AGENTS.md":
            targets.append(os.path.dirname(os.path.abspath(arg)))
        else:
            raise BsError(2, f"bs sync: not a directory or AGENTS.md: {arg}", _SYNC_NEXT)

    targets = targets or default_targets(os.getcwd())
    rep = sync_targets(targets, write=not (check or dry_run))
    if json_mode:
        print_json({"mode": "check" if check else ("dry-run" if dry_run else "write"), "drift": rep.drift, "targets": rep.targets})
    else:
        for t in rep.targets:
            print(f"[{t['name']}]")
            for it in t["items"]:
                note = f" ({it['note']})" if it["note"] else ""
                print(f"  - {it['label']}: {_STATE_TEXT[it['state']]}{note}")
        if not rep.targets:
            print("No repositories with an AGENTS.md here or in the directories directly below.")
    if check and rep.drift:
        raise BsError(1, "bs sync: drift found (see above)", "run `bs sync` to repair; fix [DRIFT] items by hand")
    if check and not json_mode:
        print("[PASS] All repositories are in sync.")
    return 0
