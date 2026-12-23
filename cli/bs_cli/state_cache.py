"""Out-of-repo ephemeral verification and review checkpoint store.

Stores pre-PR verification and per-task review state under `${XDG_STATE_HOME:-~/.local/state}/bootstrap/runs/`
so `bs next` can enforce verification and task review before advancing without writing files in the repo.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
from typing import Any


def _state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "bootstrap", "runs")


def _checkpoint_path(repo_path: str, branch: str) -> str:
    real_repo = os.path.realpath(repo_path)
    repo_key = hashlib.sha256(real_repo.encode("utf-8")).hexdigest()[:16]
    safe_branch = hashlib.sha256(branch.encode("utf-8")).hexdigest()[:16]
    return os.path.join(_state_dir(), repo_key, f"{safe_branch}.json")


def read_checkpoint(repo_path: str, branch: str) -> dict[str, Any] | None:
    """Return cached checkpoint dict for (repo_path, branch), or None if absent/corrupt."""
    path = _checkpoint_path(repo_path, branch)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_checkpoint(repo_path: str, branch: str, updates: dict[str, Any]) -> None:
    path = _checkpoint_path(repo_path, branch)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = read_checkpoint(repo_path, branch) or {}
    payload.update(
        {
            "repo": os.path.realpath(repo_path),
            "branch": branch,
            **updates,
            "updated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        }
    )
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_checkpoint(
    repo_path: str,
    branch: str,
    verified_head: str,
    role: str,
    gate: str,
    reason: str = "",
    pre_work_sha: str = "",
    orchestrator_gated: bool = False,
) -> None:
    """Persist gate verification checkpoint outside the repository (preserving review checkpoints)."""
    _save_checkpoint(
        repo_path,
        branch,
        {
            "verified_head": verified_head,
            "role": role,
            "gate": gate,
            "reason": reason,
            "pre_work_sha": pre_work_sha,
            "orchestrator_gated": bool(orchestrator_gated),
        },
    )


def mark_reviewed(repo_path: str, branch: str, head_sha: str) -> None:
    """Record that commits up to head_sha passed review, clearing any blocked marker."""
    _save_checkpoint(
        repo_path,
        branch,
        {
            "reviewed_head": head_sha,
            "blocked_head": "",
            "blocked_reason": "",
        },
    )


def mark_final_reviewed(repo_path: str, branch: str, head_sha: str) -> None:
    """Record that the full branch up to head_sha passed the end-of-plan final review."""
    _save_checkpoint(
        repo_path,
        branch,
        {
            "reviewed_head": head_sha,
            "final_reviewed_head": head_sha,
            "blocked_head": "",
            "blocked_reason": "",
        },
    )


def mark_blocked(repo_path: str, branch: str, head_sha: str, reason: str = "BLOCKED_BY_DEFECTS") -> None:
    """Record that review stopped blocked at head_sha without advancing reviewed_head."""
    _save_checkpoint(
        repo_path,
        branch,
        {
            "blocked_head": head_sha,
            "blocked_reason": reason or "BLOCKED_BY_DEFECTS",
        },
    )


def is_head_gated(repo_path: str, branch: str, head_sha: str) -> bool:
    """True when the checkpoint shows head_sha passed the required orchestrator gate."""
    data = read_checkpoint(repo_path, branch)
    if not data:
        return False
    return data.get("verified_head") == head_sha and bool(data.get("orchestrator_gated"))
