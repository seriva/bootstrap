#!/usr/bin/env bash
# Installs bs, its flows, roles, shared docs, scaffold, and the bs-* skills for every detected AI tool.
# After this, `bs install` re-installs from this repo (e.g. after a git pull).
set -euo pipefail
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/workflows/cli/bs" install "$@"
