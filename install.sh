#!/usr/bin/env bash
set -euo pipefail

DOTFILES_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILLS_SRC="$DOTFILES_DIR/workflows/skills"
SHARED_SRC="$DOTFILES_DIR/workflows/shared"
ROLES_SRC="$DOTFILES_DIR/workflows/roles"
FLOWS_SRC="$DOTFILES_DIR/workflows/flows"
CLI_SRC="$DOTFILES_DIR/workflows/cli"
BOOTSTRAP_SHARE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/bootstrap"
BOOTSTRAP_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/bootstrap"
LOCAL_BIN_DIR="$HOME/.local/bin"

# Load default paired models, with optional local user override
# shellcheck source=workflows/shared/models.env
source "$SHARED_SRC/models.env"
if [ -f "$BOOTSTRAP_CONFIG_DIR/models.env" ]; then
  # shellcheck disable=SC1091
  source "$BOOTSTRAP_CONFIG_DIR/models.env"
fi

echo "=== Universal AI Bootstrap Skills Installer ==="
echo "Scanning available AI tools on this machine..."

# detect <label> <command> <dir>...: succeeds when <command> is on PATH or any <dir> exists.
detect() {
  local label="$1" cmd="$2" dir
  shift 2
  if command -v "$cmd" >/dev/null 2>&1; then
    echo "  [✓] $label detected"
    return 0
  fi
  for dir in "$@"; do
    if [ -d "$dir" ]; then
      echo "  [✓] $label detected"
      return 0
    fi
  done
  echo "  [ ] $label not detected (skipping)"
  return 1
}

HAS_ANTIGRAVITY=false HAS_CLAUDE=false HAS_CODEX=false HAS_COPILOT=false HAS_PI=false
detect "Antigravity" agy "$HOME/.gemini" && HAS_ANTIGRAVITY=true
detect "Claude Code" claude "$HOME/.claude" && HAS_CLAUDE=true
detect "OpenAI Codex" codex "$HOME/.codex" && HAS_CODEX=true
detect "Pi" pi "$HOME/.pi" && HAS_PI=true
detect "VS Code / GitHub Copilot" code "$HOME/.config/Code" "$HOME/.vscode-server" "$HOME/.vscode-server-insiders" "$HOME/.config/github-copilot" && HAS_COPILOT=true

echo "---------------------------------------------"

# Host installation paths
AGY_SKILLS_DIR="$HOME/.gemini/config/skills"
CLAUDE_SKILLS_DIR="$HOME/.claude/skills"
CLAUDE_COMMANDS_DIR="$HOME/.claude/commands"
CODEX_SKILLS_DIR="$HOME/.codex/skills"
PI_SKILLS_DIR="$HOME/.pi/agent/skills"
PI_PROMPTS_DIR="$HOME/.pi/agent/prompts"
COPILOT_PROMPT_DIRS=(
  "$HOME/.config/Code/User/prompts"
  "$HOME/.config/github-copilot/prompts"
  "$HOME/.vscode-server/data/User/prompts"
  "$HOME/.vscode-server-insiders/data/User/prompts"
)

# Directory-based Agent Skills hosts: "FLAG|LABEL|SKILLS_DIR"
SKILL_DIR_HOSTS=(
  "$HAS_ANTIGRAVITY|Antigravity|$AGY_SKILLS_DIR"
  "$HAS_CLAUDE|Claude Code|$CLAUDE_SKILLS_DIR"
  "$HAS_CODEX|Codex|$CODEX_SKILLS_DIR"
  "$HAS_PI|Pi|$PI_SKILLS_DIR"
)

# Skills reference sibling installed skills via {{<SKILL_UPPER>_SKILL}} placeholders
# (e.g. {{BS_REVIEW_SKILL}}, {{BS_PLAN_SKILL}}), shared docs via {{BS_<DOC_UPPER>}},
# the unified CLI via {{BS_CLI}}, and default paired models.
sed_escape() {
  printf '%s' "$1" | sed 's/[&|\\]/\\&/g'
}

SHARED_SED_ARGS=(
  -e "s|{{BS_MODEL_CLAUDE}}|$(sed_escape "$BS_MODEL_CLAUDE")|g"
  -e "s|{{BS_MODEL_AGY}}|$(sed_escape "$BS_MODEL_AGY")|g"
  -e "s|{{BS_MODEL_CODEX}}|$(sed_escape "$BS_MODEL_CODEX")|g"
  -e "s|{{BS_MODEL_PI}}|$(sed_escape "$BS_MODEL_PI")|g"
  -e "s|{{BS_FIX_MODEL_CLAUDE}}|$(sed_escape "${BS_FIX_MODEL_CLAUDE:-none}")|g"
  -e "s|{{BS_FIX_MODEL_AGY}}|$(sed_escape "${BS_FIX_MODEL_AGY:-none}")|g"
  -e "s|{{BS_FIX_MODEL_CODEX}}|$(sed_escape "${BS_FIX_MODEL_CODEX:-none}")|g"
  -e "s|{{BS_FIX_MODEL_PI}}|$(sed_escape "${BS_FIX_MODEL_PI:-none}")|g"
)
# Track placeholder keys to catch collisions.
SEEN_PLACEHOLDER_KEYS=""
register_placeholder() {
  local key="$1" target="$2"
  case " $SEEN_PLACEHOLDER_KEYS " in
    *" $key "*)
      echo "Error: duplicate placeholder key {{${key}}} (collision at $target)" >&2
      exit 1
      ;;
  esac
  SEEN_PLACEHOLDER_KEYS="${SEEN_PLACEHOLDER_KEYS:+$SEEN_PLACEHOLDER_KEYS }$key"
  SHARED_SED_ARGS+=(-e "s|{{${key}}}|$(sed_escape "$target")|g")
}
# Shared docs and role briefs are referenced as {{BS_<NAME_UPPER>}}
# (conventions-core.md -> {{BS_CONVENTIONS_CORE}}, role-implementer.md -> {{BS_ROLE_IMPLEMENTER}}),
# so every doc can cite every other.
for doc_path in "$SHARED_SRC"/*.md; do
  [ -f "$doc_path" ] || continue
  doc_name="$(basename "$doc_path" .md)"
  doc_key="BS_$(printf '%s' "$doc_name" | tr '[:lower:]-' '[:upper:]_')"
  register_placeholder "$doc_key" "$BOOTSTRAP_SHARE_DIR/$doc_name.md"
done
for role_path in "$ROLES_SRC"/*.md; do
  [ -f "$role_path" ] || continue
  role_name="$(basename "$role_path" .md)"
  role_key="BS_$(printf '%s' "$role_name" | tr '[:lower:]-' '[:upper:]_')"
  register_placeholder "$role_key" "$BOOTSTRAP_SHARE_DIR/roles/$role_name.md"
done

CLI_DEST="$BOOTSTRAP_SHARE_DIR/cli"
CLI_BIN="$CLI_DEST/bs"
register_placeholder "BS_CLI" "$CLI_BIN"

# Install unified `bs` CLI package, resolved models.env, paths.json, and shared docs once per user.
mkdir -p "$CLI_DEST/bs_cli"
cp "$CLI_SRC/bs" "$CLI_BIN"
chmod 755 "$CLI_BIN"
for py_path in "$CLI_SRC"/bs_cli/*.py; do
  [ -f "$py_path" ] || continue
  cp "$py_path" "$CLI_DEST/bs_cli/$(basename "$py_path")"
done
# Prune stale modules inside cli/bs_cli/ and remove retired scripts/ dir from prior installs.
for installed_py in "$CLI_DEST"/bs_cli/*.py; do
  [ -f "$installed_py" ] || continue
  if [ ! -f "$CLI_SRC/bs_cli/$(basename "$installed_py")" ]; then
    rm -f "$installed_py"
    echo "Removed stale $installed_py"
  fi
done
rm -rf "$CLI_DEST/bs_cli/__pycache__"
if [ -d "$BOOTSTRAP_SHARE_DIR/scripts" ]; then
  rm -rf "$BOOTSTRAP_SHARE_DIR/scripts"
  echo "Removed retired $BOOTSTRAP_SHARE_DIR/scripts"
fi

# Install co-located workflow folders (`flows/<name>/{workflow.json,rules.md}` + meta-schema) and prune stale/retired dirs.
FLOWS_DEST="$BOOTSTRAP_SHARE_DIR/flows"
mkdir -p "$FLOWS_DEST"
cp "$FLOWS_SRC/workflow.schema.json" "$FLOWS_DEST/workflow.schema.json"
for flow_dir in "$FLOWS_SRC"/*/; do
  [ -d "$flow_dir" ] || continue
  flow_name="$(basename "$flow_dir")"
  flow_dest="$FLOWS_DEST/$flow_name"
  mkdir -p "$flow_dest"
  for flow_file in "$flow_dir"/*; do
    [ -f "$flow_file" ] || continue
    cp "$flow_file" "$flow_dest/$(basename "$flow_file")"
  done
  for installed_file in "$flow_dest"/*; do
    [ -f "$installed_file" ] || continue
    if [ ! -f "$flow_dir/$(basename "$installed_file")" ]; then
      rm -f "$installed_file"
      echo "Removed stale $installed_file"
    fi
  done
done
for installed_flow in "$FLOWS_DEST"/*/; do
  [ -d "$installed_flow" ] || continue
  flow_name="$(basename "$installed_flow")"
  if [ ! -d "$FLOWS_SRC/$flow_name" ]; then
    rm -rf "$installed_flow"
    echo "Removed stale $installed_flow"
  fi
done
for retired_dir in "$BOOTSTRAP_SHARE_DIR/schemas" "$BOOTSTRAP_SHARE_DIR/rules"; do
  if [ -d "$retired_dir" ]; then
    rm -rf "$retired_dir"
    echo "Removed retired $retired_dir"
  fi
done
if [ -f "$BOOTSTRAP_SHARE_DIR/workflow.schema.json" ]; then
  rm -f "$BOOTSTRAP_SHARE_DIR/workflow.schema.json"
  echo "Removed retired $BOOTSTRAP_SHARE_DIR/workflow.schema.json"
fi

# Install and render role briefs under roles/ and prune stale ones.
ROLES_DEST="$BOOTSTRAP_SHARE_DIR/roles"
mkdir -p "$ROLES_DEST"
for role_path in "$ROLES_SRC"/*.md; do
  [ -f "$role_path" ] || continue
  role_name="$(basename "$role_path")"
  sed "${SHARED_SED_ARGS[@]}" "$role_path" > "$ROLES_DEST/$role_name"
done
for installed_role in "$ROLES_DEST"/*.md; do
  [ -f "$installed_role" ] || continue
  if [ ! -f "$ROLES_SRC/$(basename "$installed_role")" ]; then
    rm -f "$installed_role"
    echo "Removed stale $installed_role"
  fi
done

# Persist resolved default/overridden models for the installed CLI.
cat > "$CLI_DEST/models.env" <<EOF
BS_MODEL_CLAUDE="${BS_MODEL_CLAUDE}"
BS_MODEL_AGY="${BS_MODEL_AGY}"
BS_MODEL_CODEX="${BS_MODEL_CODEX}"
BS_MODEL_PI="${BS_MODEL_PI}"
BS_FIX_MODEL_CLAUDE="${BS_FIX_MODEL_CLAUDE:-none}"
BS_FIX_MODEL_AGY="${BS_FIX_MODEL_AGY:-none}"
BS_FIX_MODEL_CODEX="${BS_FIX_MODEL_CODEX:-none}"
BS_FIX_MODEL_PI="${BS_FIX_MODEL_PI:-none}"
EOF

for doc_path in "$SHARED_SRC"/*.md; do
  [ -f "$doc_path" ] || continue
  doc_name="$(basename "$doc_path")"
  sed "${SHARED_SED_ARGS[@]}" "$doc_path" > "$BOOTSTRAP_SHARE_DIR/$doc_name"
done
# The share dir holds only what this installer puts there: drop docs the repo no longer ships.
for installed_path in "$BOOTSTRAP_SHARE_DIR"/*.md; do
  [ -f "$installed_path" ] || continue
  if [ ! -f "$SHARED_SRC/${installed_path#"$BOOTSTRAP_SHARE_DIR"/}" ]; then
    rm -f "$installed_path"
    echo "Removed stale $installed_path"
  fi
done

# Safely expose `bs` on ~/.local/bin/bs without clobbering unrelated user binaries.
mkdir -p "$LOCAL_BIN_DIR"
if [ -L "$LOCAL_BIN_DIR/bs" ]; then
  link_target="$(readlink "$LOCAL_BIN_DIR/bs" || true)"
  case "$link_target" in
    "$BOOTSTRAP_SHARE_DIR/"* | "$DOTFILES_DIR/"*)
      ln -sfn "$CLI_BIN" "$LOCAL_BIN_DIR/bs"
      echo "Linked $LOCAL_BIN_DIR/bs -> $CLI_BIN"
      ;;
  esac
elif [ ! -e "$LOCAL_BIN_DIR/bs" ]; then
  ln -s "$CLI_BIN" "$LOCAL_BIN_DIR/bs"
  echo "Linked $LOCAL_BIN_DIR/bs -> $CLI_BIN"
fi

echo "Installed CLI and shared docs to $BOOTSTRAP_SHARE_DIR"
echo "  Models: claude=$BS_MODEL_CLAUDE, agy=$BS_MODEL_AGY, codex=$BS_MODEL_CODEX, pi=$BS_MODEL_PI"
echo "  Fix models: claude=${BS_FIX_MODEL_CLAUDE:-none}, agy=${BS_FIX_MODEL_AGY:-none}, codex=${BS_FIX_MODEL_CODEX:-none}, pi=${BS_FIX_MODEL_PI:-none}"

# Skill names and their placeholder keys, computed once (only the path pattern varies per render).
SKILL_NAMES=()
SKILL_KEYS=()
for s_dir in "$SKILLS_SRC"/*/; do
  [ -e "$s_dir" ] || continue
  s_name="$(basename "$s_dir")"
  SKILL_NAMES+=("$s_name")
  SKILL_KEYS+=("$(printf '%s' "$s_name" | tr '[:lower:]-' '[:upper:]_')_SKILL")
done

render_skill() {
  local src_file="$1"
  local pattern
  pattern=$(sed_escape "$2")
  local sed_args=("${SHARED_SED_ARGS[@]}") i
  for i in "${!SKILL_NAMES[@]}"; do
    sed_args+=(-e "s|{{${SKILL_KEYS[$i]}}}|${pattern//\{SKILL\}/${SKILL_NAMES[$i]}}|g")
  done
  sed "${sed_args[@]}" "$src_file"
}

copy_skill() {
  local src="$1"
  local dest="$2"
  local path_pattern="$3"

  if [ -L "$dest" ]; then
    rm -f "$dest"
  fi
  mkdir -p "$dest"

  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$src/" "$dest/"
  else
    cp -a "$src/." "$dest/"
  fi
  render_skill "$src/SKILL.md" "$path_pattern" > "$dest/SKILL.md"
}

strip_frontmatter() {
  awk 'BEGIN{c=0} /^---$/{if(c<2){c++; next}} c>=2{print}'
}

# Host dirs are shared with the user's own skills, so only names this installer owns are pruned:
# the bs-* prefix and the skill names used before the bs-* rename.
RETIRED_SKILL_NAMES=(design-plan execute-plan dev-loop)

# prune_stale <dir> <suffix>: remove installer-owned entries (<skill><suffix>) of skills no longer shipped.
prune_stale() {
  local dir="$1" suffix="$2" path name current stale
  [ -d "$dir" ] || return 0
  local candidates=("$dir"/bs-*"$suffix")
  for name in "${RETIRED_SKILL_NAMES[@]}"; do
    candidates+=("$dir/$name$suffix")
  done
  for path in "${candidates[@]}"; do
    [ -e "$path" ] || [ -L "$path" ] || continue
    name="$(basename "$path")"
    name="${name%"$suffix"}"
    stale=true
    for current in "${SKILL_NAMES[@]}"; do
      if [ "$current" = "$name" ]; then stale=false; fi
    done
    if [ "$stale" = true ]; then
      rm -rf "$path"
      echo "Removed stale $path"
    fi
  done
}

for skill_path in "$SKILLS_SRC"/*/; do
  [ -e "$skill_path" ] || continue
  skill_name="$(basename "$skill_path")"
  skill_file="$skill_path/SKILL.md"
  # Raw frontmatter value: strip one pair of surrounding quotes if present, then
  # escape backslashes and embedded double quotes so the emitted `description: "%s"`
  # is valid YAML even when the text contains `: `.
  skill_desc=$(grep -E "^description:" "$skill_file" 2>/dev/null | head -n 1 | sed -e 's/^description:[[:space:]]*//' -e 's/^"\(.*\)"$/\1/' || true)
  skill_desc=${skill_desc:-"Autonomous $skill_name workflow"}
  skill_desc_yaml=$(printf '%s' "$skill_desc" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')

  echo "Deploying skill: $skill_name"

  # 1–3. Directory-based Agent Skills hosts (Antigravity, Claude Code, Codex, Pi)
  for entry in "${SKILL_DIR_HOSTS[@]}"; do
    IFS='|' read -r enabled label host_dir <<< "$entry"
    [ "$enabled" = true ] || continue
    copy_skill "$skill_path" "$host_dir/$skill_name" "$host_dir/{SKILL}/SKILL.md"
    if [ "$label" = "Claude Code" ]; then
      mkdir -p "$CLAUDE_COMMANDS_DIR"
      cat << EOF > "$CLAUDE_COMMANDS_DIR/$skill_name.md"
Execute the $skill_name workflow for the following input:
\$ARGUMENTS
EOF
      echo "  -> [$label] Installed skill ($host_dir/$skill_name) and command (/$skill_name)"
    elif [ "$label" = "Pi" ]; then
      # Prompt template wrapper: exposes /<skill> like Claude's command does;
      # the template tells the model to load the installed skill and appends the arguments.
      mkdir -p "$PI_PROMPTS_DIR"
      {
        printf -- '---\ndescription: "%s"\n---\n' "$skill_desc_yaml"
        printf 'Load the %s skill and execute its workflow for the following input:\n\n$ARGUMENTS\n' "$skill_name"
      } > "$PI_PROMPTS_DIR/$skill_name.md"
      echo "  -> [$label] Installed skill ($host_dir/$skill_name) and prompt (/$skill_name)"
    else
      echo "  -> [$label] Installed to $host_dir/$skill_name"
    fi
  done

  # 4. VS Code / GitHub Copilot (Prompt File)
  if [ "$HAS_COPILOT" = true ]; then
    for pdir in "${COPILOT_PROMPT_DIRS[@]}"; do
      parent_dir="$(dirname "$pdir")"
      if [ -d "$parent_dir" ]; then
        mkdir -p "$pdir"
        {
          printf -- '---\nname: %s\ndescription: "%s"\n---\n' "$skill_name" "$skill_desc_yaml"
          render_skill "$skill_file" "$pdir/{SKILL}.prompt.md" | strip_frontmatter
        } > "$pdir/$skill_name.prompt.md"
        echo "  -> [Copilot] Installed prompt to $pdir/$skill_name.prompt.md"
      fi
    done
  fi
done

for entry in "${SKILL_DIR_HOSTS[@]}"; do
  IFS='|' read -r enabled label host_dir <<< "$entry"
  [ "$enabled" = true ] || continue
  prune_stale "$host_dir" ""
done
if [ "$HAS_CLAUDE" = true ]; then
  prune_stale "$CLAUDE_COMMANDS_DIR" ".md"
fi
if [ "$HAS_PI" = true ]; then
  prune_stale "$PI_PROMPTS_DIR" ".md"
fi
if [ "$HAS_COPILOT" = true ]; then
  for pdir in "${COPILOT_PROMPT_DIRS[@]}"; do
    prune_stale "$pdir" ".prompt.md"
  done
fi

# Emit paths.json so `bs prompt` and `bs schema --validate` resolve installed docs and skills.
python3 - "$CLI_DEST/paths.json" "$CLI_BIN" "$BOOTSTRAP_SHARE_DIR" \
  "$HAS_ANTIGRAVITY" "$AGY_SKILLS_DIR" \
  "$HAS_CLAUDE" "$CLAUDE_SKILLS_DIR" \
  "$HAS_CODEX" "$CODEX_SKILLS_DIR" \
  "$HAS_PI" "$PI_SKILLS_DIR" \
  "${SKILL_NAMES[@]}" <<'PYEOF'
import json, os, sys

out_path, cli_bin, share_dir = sys.argv[1], sys.argv[2], sys.argv[3]
pairs = [
    ("agy", sys.argv[4] == "true", sys.argv[5]),
    ("claude", sys.argv[6] == "true", sys.argv[7]),
    ("codex", sys.argv[8] == "true", sys.argv[9]),
    ("pi", sys.argv[10] == "true", sys.argv[11]),
]
skills = sys.argv[12:]

docs = {}
for fname in sorted(os.listdir(share_dir)):
    if fname.endswith(".md"):
        docs[fname[:-3]] = os.path.join(share_dir, fname)
roles_dir = os.path.join(share_dir, "roles")
if os.path.isdir(roles_dir):
    for fname in sorted(os.listdir(roles_dir)):
        if fname.endswith(".md"):
            docs[fname[:-3]] = os.path.join(roles_dir, fname)

hosts = {}
for name, enabled, sdir in pairs:
    if enabled:
        hosts[name] = {s: os.path.join(sdir, s, "SKILL.md") for s in skills}

payload = {
    "cli": cli_bin,
    "share_dir": share_dir,
    "flows_dir": os.path.join(share_dir, "flows"),
    "roles_dir": roles_dir,
    "docs": docs,
    "skills": {},
    "hosts": hosts,
}
# Populate default skills map from the first enabled host so `bs prompt` always finds bs-probe.
for name in ("claude", "agy", "codex", "pi"):
    if name in hosts:
        payload["skills"] = dict(hosts[name])
        break

with open(out_path, "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=2)
    f.write("\n")
PYEOF

echo "=== Installation Finished ==="
