"""Role provider/model/effort routing (`bs role resolve`)."""

from __future__ import annotations

from bs_cli.util import PROVIDERS, BsError, load_models, print_json

_ROLE_USAGE = """\
Usage: bs role resolve --host <provider> --role <role> [options]
  --host <provider>          Host provider: claude, agy, codex, pi, or host
  --host-model <model>       Active session model (optional; reused for same-provider roles and skips redundant fix escalation)
  --role <role>              implementer | phase-implementer | fixer | reviewer
  --pairing                  Enable cross-provider pairing (reviewer != implementer)
  --implementer <provider>   Explicit implementer provider (claude|agy|codex|pi|host)
  --reviewer <provider>      Explicit reviewer provider (claude|agy|codex|pi|host)
  --implementer-model <m>    Explicit model flag for implementer / phase-implementer / fixer
  --reviewer-model <m>       Explicit model flag for reviewer
  --has-delegate             Orchestrator delegate_task is available
  --reachable <csv>          Providers reachable via delegate_task (implies --has-delegate)
Prints KEY=value lines: PROVIDER, VIA, MODEL, EFFORT, ON_UNAVAILABLE, NOTE.
  VIA            delegate_task | pending-review
  ON_UNAVAILABLE stop | pending-review | fallback:delegate_task:<model>
Exit: 0 ok, 2 usage, 3 role requires T3 Code (delegate_task) or requested provider is unreachable.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_ROLE_NEXT_USAGE = "fix the call (bs role resolve --host <provider> --role <role> ...), then retry"
_VALID_PROVIDERS = set(PROVIDERS) | {"host"}
_VALID_ROLES = {"implementer", "phase-implementer", "fixer", "reviewer"}
_REACHABLE_ALIASES = {
    "claudeAgent": "claude",
    "antigravity": "agy",
    "openai": "codex",
    "codexAgent": "codex",
}


def resolve_role_spec(
    host: str,
    role: str,
    host_model: str = "",
    pairing: bool = False,
    implementer_flag: str = "",
    reviewer_flag: str = "",
    implementer_model: str = "",
    reviewer_model: str = "",
    has_delegate: bool = False,
    reachable_csv: str = "",
) -> dict[str, str]:
    """Compute provider, dispatch mechanism, model, effort, and fallback policy for a role."""
    if not host or host not in _VALID_PROVIDERS or role not in _VALID_ROLES:
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
    if implementer_flag and implementer_flag not in _VALID_PROVIDERS:
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
    if reviewer_flag and reviewer_flag not in _VALID_PROVIDERS:
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)

    models = load_models()
    if reachable_csv:
        has_delegate = True

    def alias(p: str) -> str:
        return host if p == "host" else p

    reachable_set: set[str] | None = None
    if has_delegate and reachable_csv:
        reachable_set = set()
        for raw in reachable_csv.split(","):
            item = "".join(raw.split())
            if item:
                reachable_set.add(_REACHABLE_ALIASES.get(item, item))

    def delegate_reaches(p: str) -> bool:
        if not has_delegate:
            return False
        if reachable_set is None:
            return p in PROVIDERS
        return p in reachable_set

    def default_model_of(p: str) -> str:
        return models.get(f"BS_MODEL_{p.upper()}", "none") if p in PROVIDERS else "none"

    def fix_model_of(p: str) -> str:
        return models.get(f"BS_FIX_MODEL_{p.upper()}", "none") if p in PROVIDERS else "none"

    notes: list[str] = []
    implementer = alias(implementer_flag) if implementer_flag else host

    if reviewer_flag:
        reviewer = alias(reviewer_flag)
    elif pairing or implementer_flag:
        reviewer = ""
        for cand in PROVIDERS:
            if cand != implementer and delegate_reaches(cand):
                reviewer = cand
                break
        if not reviewer:
            reviewer = implementer
            if role == "reviewer" and has_delegate:
                notes.append(f"no other provider reachable for pairing; reviewing with {reviewer}")
    else:
        reviewer = host

    if role in ("implementer", "phase-implementer", "fixer"):
        provider = implementer
        flag_model = implementer_model
        explicit_provider = bool(implementer_flag)
        fail_policy = "stop"
    else:
        provider = reviewer
        flag_model = reviewer_model
        explicit_provider = bool(reviewer_flag)
        fail_policy = "pending-review"

    if not has_delegate:
        if role == "reviewer" and not explicit_provider:
            notes.append("orchestrated review requires T3 Code (delegate_task); report PENDING_REVIEW")
            return {
                "PROVIDER": provider,
                "VIA": "pending-review",
                "MODEL": "none",
                "EFFORT": "none",
                "ON_UNAVAILABLE": "pending-review",
                "NOTE": "; ".join(notes),
            }
        raise BsError(
            3,
            f"bs role resolve: orchestrated role '{role}' requires T3 Code (delegate_task)",
            "stop and report that orchestrated workflows require T3 Code (delegate_task); use /bs-task or /bs-probe for local inline work",
        )

    if not delegate_reaches(provider):
        if role == "reviewer" and not explicit_provider:
            notes.append(f"{provider} is not reachable via delegate_task; report PENDING_REVIEW")
            return {
                "PROVIDER": provider,
                "VIA": "pending-review",
                "MODEL": "none",
                "EFFORT": "none",
                "ON_UNAVAILABLE": "pending-review",
                "NOTE": "; ".join(notes),
            }
        raise BsError(
            3,
            f"bs role resolve: {provider} is not reachable via delegate_task",
            f"stop and report that {provider} is unavailable via delegate_task; never substitute another provider silently",
        )

    effort = "high" if role in ("reviewer", "fixer") else "medium"
    normal_model = host_model if (provider == host and host_model) else default_model_of(provider)

    if flag_model:
        model = flag_model
        on_unavailable = fail_policy
    elif role == "fixer":
        fix_model = fix_model_of(provider)
        if fix_model not in ("", "none") and normal_model != fix_model:
            model = fix_model
            on_unavailable = f"fallback:delegate_task:{normal_model}"
            notes.append(f"escalating Defect Fixer to {fix_model}")
        else:
            model = normal_model
            on_unavailable = "stop"
    else:
        model = normal_model
        on_unavailable = fail_policy

    return {
        "PROVIDER": provider,
        "VIA": "delegate_task",
        "MODEL": model,
        "EFFORT": effort,
        "ON_UNAVAILABLE": on_unavailable,
        "NOTE": "; ".join(notes) if notes else "none",
    }


def cmd_role(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] != "resolve":
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
    rest = args[1:]
    opts: dict[str, str] = {}
    pairing = False
    has_delegate = False
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in (
            "--host",
            "--host-model",
            "--role",
            "--implementer",
            "--reviewer",
            "--implementer-model",
            "--reviewer-model",
            "--reachable",
        ):
            if i + 1 >= len(rest):
                raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
            opts[arg] = rest[i + 1]
            i += 2
        elif arg == "--pairing":
            pairing = True
            i += 1
        elif arg == "--has-delegate":
            has_delegate = True
            i += 1
        elif arg in ("-h", "--help"):
            raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
        else:
            raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)

    res = resolve_role_spec(
        host=opts.get("--host", ""),
        role=opts.get("--role", ""),
        host_model=opts.get("--host-model", ""),
        pairing=pairing,
        implementer_flag=opts.get("--implementer", ""),
        reviewer_flag=opts.get("--reviewer", ""),
        implementer_model=opts.get("--implementer-model", ""),
        reviewer_model=opts.get("--reviewer-model", ""),
        has_delegate=has_delegate,
        reachable_csv=opts.get("--reachable", ""),
    )
    if json_mode:
        print_json(res)
    else:
        print("\n".join(f"{k}={v}" for k, v in res.items()))
    return 0
