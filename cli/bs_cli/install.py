"""Machine-wide installer (`bs install`): deploys the CLI, flows, roles, shared docs, scaffold, and skills."""

from __future__ import annotations

import json
import os
import shutil
from typing import Any, Callable

from bs_cli.roles import model_warnings
from bs_cli.util import CLI_DIR, BsError, BsParser, bs_home, load_models, load_paths, print_json, user_models_env

_USAGE = """\
Usage: bs install [--source <bootstrap-repo>]
Installs the bs CLI, workflow flows, role briefs, shared docs, scaffold, and the bs-* skills for every
detected AI tool (Antigravity, Claude Code, Codex, Pi), and removes bs-* entries
the repo no longer ships. Without --source it installs from the repo this bs was installed from."""
_NEXT = "fix the call (bs install [--source <bootstrap-repo>]), then retry"


def _home(*parts: str) -> str:
    return os.path.join(os.path.expanduser("~"), *parts)


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _write(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _key(name: str) -> str:
    """conventions-core -> CONVENTIONS_CORE."""
    return name.upper().replace("-", "_")


def _md_names(directory: str) -> list[str]:
    return sorted(n[:-3] for n in os.listdir(directory) if n.endswith(".md")) if os.path.isdir(directory) else []


def _detected(cmd: str, *dirs: str) -> bool:
    return shutil.which(cmd) is not None or any(os.path.isdir(d) for d in dirs)


def _skill_description(skill_md: str, name: str) -> str:
    """Frontmatter description, unquoted, then escaped for a double-quoted YAML string."""
    desc = ""
    for line in _read(skill_md).splitlines():
        if line.startswith("description:"):
            desc = line[len("description:") :].strip()
            if len(desc) >= 2 and desc[0] == '"' and desc[-1] == '"':
                desc = desc[1:-1]
            break
    desc = desc or f"Autonomous {name} workflow"
    return desc.replace("\\", "\\\\").replace('"', '\\"')


class _Installer:
    def __init__(self, source: str) -> None:
        self.src = os.path.join(source, "workflows")
        self.source = source
        self.share = bs_home()
        self.cli_dest = os.path.join(self.share, "cli")
        self.cli_bin = os.path.join(self.cli_dest, "bs")
        self.skills = sorted(
            n for n in os.listdir(os.path.join(self.src, "skills")) if os.path.isfile(os.path.join(self.src, "skills", n, "SKILL.md"))
        )
        self.log: list[str] = []
        self.removed: list[str] = []
        # provider -> skills dir, for directory-based Agent Skills hosts.
        self.skill_hosts = {
            "agy": (_detected("agy", _home(".gemini")), _home(".gemini", "config", "skills"), "Antigravity"),
            "claude": (_detected("claude", _home(".claude")), _home(".claude", "skills"), "Claude Code"),
            "codex": (_detected("codex", _home(".codex")), _home(".codex", "skills"), "Codex"),
            "pi": (_detected("pi", _home(".pi")), _home(".pi", "agent", "skills"), "Pi"),
        }
        self.placeholders = self._placeholders()

    # -- rendering ---------------------------------------------------------

    def _placeholders(self) -> dict[str, str]:
        """{{BS_<DOC>}} for shared docs and role briefs, plus {{BS_CLI}}; duplicate keys are an error."""
        out: dict[str, str] = {}

        def add(key: str, value: str) -> None:
            if key in out:
                raise BsError(1, f"bs install: duplicate placeholder key {{{{{key}}}}} (collision at {value})", "rename one of the colliding docs, then retry")
            out[key] = value

        for name in _md_names(os.path.join(self.src, "shared")):
            add(f"BS_{_key(name)}", os.path.join(self.share, f"{name}.md"))
        for name in _md_names(os.path.join(self.src, "roles")):
            add(f"BS_{_key(name)}", os.path.join(self.share, "roles", f"{name}.md"))
        add("BS_CLI", self.cli_bin)
        return out

    def render(self, text: str, skill_pattern: str | None = None) -> str:
        """Fill placeholders; {{<SKILL>_SKILL}} becomes skill_pattern with {SKILL} set to the skill name."""
        for key, value in self.placeholders.items():
            text = text.replace(f"{{{{{key}}}}}", value)
        if skill_pattern is not None:
            for name in self.skills:
                text = text.replace(f"{{{{{_key(name)}_SKILL}}}}", skill_pattern.replace("{SKILL}", name))
        return text

    # -- file helpers --------------------------------------------------------

    def remove(self, path: str) -> None:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        self.removed.append(path)

    def mirror(self, src_dir: str, dest_dir: str, transform: Callable[[str], str] | None = None, suffix: str = "") -> None:
        """Copy the files named *suffix in src_dir to dest_dir and remove the dest files src_dir no longer has."""
        os.makedirs(dest_dir, exist_ok=True)
        wanted = {n for n in os.listdir(src_dir) if n.endswith(suffix) and os.path.isfile(os.path.join(src_dir, n))}
        for name in sorted(wanted):
            src = os.path.join(src_dir, name)
            if transform is None:
                shutil.copyfile(src, os.path.join(dest_dir, name))
            else:
                _write(os.path.join(dest_dir, name), transform(_read(src)))
        for name in sorted(os.listdir(dest_dir)):
            path = os.path.join(dest_dir, name)
            if name.endswith(suffix) and os.path.isfile(path) and name not in wanted:
                self.remove(path)

    # -- steps ---------------------------------------------------------------

    def install_cli(self) -> None:
        cli_src = os.path.join(self.source, "cli")
        os.makedirs(self.cli_dest, exist_ok=True)
        shutil.copyfile(os.path.join(cli_src, "bs"), self.cli_bin)
        os.chmod(self.cli_bin, 0o755)
        self.mirror(os.path.join(cli_src, "bs_cli"), os.path.join(self.cli_dest, "bs_cli"), suffix=".py")
        shutil.rmtree(os.path.join(self.cli_dest, "bs_cli", "__pycache__"), ignore_errors=True)

    def install_flows(self) -> None:
        flows_src, flows_dest = os.path.join(self.src, "flows"), os.path.join(self.share, "flows")
        os.makedirs(flows_dest, exist_ok=True)
        shutil.copyfile(os.path.join(flows_src, "workflow.schema.json"), os.path.join(flows_dest, "workflow.schema.json"))
        flows = {n for n in os.listdir(flows_src) if os.path.isdir(os.path.join(flows_src, n))}
        for name in sorted(flows):
            self.mirror(os.path.join(flows_src, name), os.path.join(flows_dest, name))
        for name in sorted(os.listdir(flows_dest)):
            if os.path.isdir(os.path.join(flows_dest, name)) and name not in flows:
                self.remove(os.path.join(flows_dest, name))

    def install_docs(self) -> None:
        self.mirror(os.path.join(self.src, "roles"), os.path.join(self.share, "roles"), self.render, ".md")
        # Only top-level *.md files are mirrored, so stale shared docs are pruned while user files (models.env, state/) stay untouched.
        self.mirror(os.path.join(self.src, "shared"), self.share, self.render, ".md")
        # Models come only from the user's own models.env, read on every run; an earlier install left defaults here.
        stale_models = os.path.join(self.cli_dest, "models.env")
        if os.path.exists(stale_models):
            self.remove(stale_models)

    def install_scaffold(self) -> None:
        dest = os.path.join(self.share, "scaffold")
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(os.path.join(self.source, "scaffold"), dest)

    def link_bin(self) -> None:
        """Point ~/.local/bin/bs at the installed CLI without clobbering an unrelated user binary."""
        link = _home(".local", "bin", "bs")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.islink(link):
            target = os.readlink(link)
            norm_target = os.path.abspath(os.path.join(os.path.dirname(link), target))
            owned_roots = {
                os.path.abspath(self.share),
                os.path.abspath(self.source),
                os.path.abspath(_home(".bootstrap")),
                os.path.abspath(_home(".local", "share", "bootstrap")),
            }
            xdg_data = (os.environ.get("XDG_DATA_HOME") or "").strip()
            if xdg_data:
                owned_roots.add(os.path.abspath(os.path.join(os.path.expanduser(xdg_data), "bootstrap")))
            if not any(norm_target.startswith(root + os.sep) for root in owned_roots):
                self.log.append(f"Left {link} alone (points to {target}, not a bootstrap link)")
                return
            os.remove(link)
        elif os.path.exists(link):
            self.log.append(f"Left {link} alone (not a bootstrap link)")
            return
        os.symlink(self.cli_bin, link)
        self.log.append(f"Linked {link} -> {self.cli_bin}")

    def install_skills(self) -> list[str]:
        installed: list[str] = []
        for name in self.skills:
            skill_src = os.path.join(self.src, "skills", name)
            skill_md = os.path.join(skill_src, "SKILL.md")
            desc = _skill_description(skill_md, name)
            for provider, (enabled, host_dir, label) in self.skill_hosts.items():
                if not enabled:
                    continue
                dest = os.path.join(host_dir, name)
                if os.path.islink(dest) or os.path.isfile(dest):
                    os.remove(dest)
                shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(skill_src, dest, symlinks=True)
                _write(os.path.join(dest, "SKILL.md"), self.render(_read(skill_md), os.path.join(host_dir, "{SKILL}", "SKILL.md")))
                installed.append(os.path.join(dest, "SKILL.md"))
                # Pi needs a prompt template to expose the skill as /<skill>.
                if provider == "pi":
                    path = _home(".pi", "agent", "prompts", f"{name}.md")
                    _write(
                        path,
                        f'---\ndescription: "{desc}"\n---\n'
                        f"Load the {name} skill and execute its workflow for the following input:\n\n$ARGUMENTS\n",
                    )
                    installed.append(path)
        return installed

    def prune_skills(self) -> None:
        """Host dirs are shared with the user's own entries, so only bs-* names (owned here) are pruned."""
        dirs: list[tuple[str, str]] = [(host_dir, "") for enabled, host_dir, _ in self.skill_hosts.values() if enabled]
        if self.skill_hosts["pi"][0]:
            dirs.append((_home(".pi", "agent", "prompts"), ".md"))
        for directory, suffix in dirs:
            if not os.path.isdir(directory):
                continue
            for entry in sorted(os.listdir(directory)):
                if entry.startswith("bs-") and entry.endswith(suffix) and entry[: len(entry) - len(suffix)] not in self.skills:
                    self.remove(os.path.join(directory, entry))

    def write_paths(self) -> None:
        roles_dir = os.path.join(self.share, "roles")
        docs = {n: os.path.join(self.share, f"{n}.md") for n in _md_names(self.share)}
        docs.update({n: os.path.join(roles_dir, f"{n}.md") for n in _md_names(roles_dir)})
        hosts = {
            provider: {s: os.path.join(host_dir, s, "SKILL.md") for s in self.skills}
            for provider, (enabled, host_dir, _) in self.skill_hosts.items()
            if enabled
        }
        # Default skill map from the first enabled host so `bs prompt` always finds bs-probe.
        first = next((hosts[p] for p in ("claude", "agy", "codex", "pi") if p in hosts), {})
        payload = {
            "cli": self.cli_bin,
            "source": self.source,
            "share_dir": self.share,
            "flows_dir": os.path.join(self.share, "flows"),
            "roles_dir": roles_dir,
            "scaffold_dir": os.path.join(self.share, "scaffold"),
            "docs": docs,
            "skills": dict(first),
            "hosts": hosts,
        }
        _write(os.path.join(self.cli_dest, "paths.json"), json.dumps(payload, indent=2) + "\n")

    def run(self) -> dict[str, Any]:
        models, _ = load_models()
        self.install_cli()
        self.install_flows()
        self.install_docs()
        self.install_scaffold()
        self.link_bin()
        installed = self.install_skills()
        self.prune_skills()
        self.write_paths()
        return {
            "share_dir": self.share,
            "cli": self.cli_bin,
            "hosts": [label for enabled, _, label in self.skill_hosts.values() if enabled],
            "skills": installed,
            "removed": self.removed,
            "log": self.log,
            "models": {k: v for k, v in sorted(models.items()) if k.startswith("BS_")},
            "models_file": user_models_env(),
            "model_warnings": model_warnings(models),
        }


def _default_source() -> str:
    """The repo this bs runs from, else the one recorded at install time."""
    here = os.path.dirname(CLI_DIR)
    if os.path.isdir(os.path.join(here, "workflows", "skills")):
        return here
    return load_paths().get("source", "")


def cmd_install(args: list[str], json_mode: bool = False) -> int:
    parser = BsParser(_USAGE, _NEXT, prefix="bs install")
    parser.add_argument("--source", default="")
    opts, _ = parser.parse(args)
    source = os.path.realpath(opts.source or _default_source())
    for need in ("cli/bs_cli", "workflows/skills", "workflows/flows", "scaffold"):
        if not os.path.isdir(os.path.join(source, need)):
            raise BsError(2, f"bs install: {source} is not a bootstrap repo (no {need}/)", "pass --source <bootstrap-repo>, or run ./install.sh from the repo")

    result = _Installer(source).run()
    if json_mode:
        print_json(result)
        return 0
    print(f"Installed bs CLI, flows, roles, shared docs, and scaffold to {result['share_dir']}")
    print(f"Hosts: {', '.join(result['hosts']) or 'none detected'}")
    for line in result["log"]:
        print(f"  {line}")
    for path in result["skills"]:
        print(f"  installed {path}")
    for path in result["removed"]:
        print(f"  removed stale {path}")
    settings = ", ".join(f"{k}={v}" for k, v in result["models"].items()) or "none (every role runs on your current tool)"
    print(f"Models: {settings} from {result['models_file']} (read on every run; `bs models --host <provider>` shows each role's route)")
    for warning in result["model_warnings"]:
        print(f"warning: {warning}")
    return 0
