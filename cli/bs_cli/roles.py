"""Role routing (`bs role resolve`) and the model settings report (`bs models`).

Each role runs on a route, `<provider>[:<model>][@<effort>]`, in either the `low` (default) or `high` tier
(`--tier low|high`). Explicit role flags (`--implementer`, `--reviewer`) win, then the tier's keys in models.env
(low: BS_IMPLEMENTER, BS_REVIEWER; high: BS_IMPLEMENTER_HIGH, BS_REVIEWER_HIGH, falling back to the low keys), else
the host tool with its current model. `fixer` routes to the active tier's `implementer` (provider and model, without
borrowing its effort). A route without a model runs that provider's own default ("none"). A route without an effort
runs at high effort."""

from __future__ import annotations

import json
import os

from bs_cli.util import PROVIDERS, BsError, BsParser, load_models, print_json, user_models_env

_ROLE_USAGE = """\
Usage: bs role resolve --host <provider> --role <role> [options]
  --host <provider>          Host provider: claude, agy, codex, pi, or host
  --host-model <model>       The host tool's current model, for roles that run on the host
  --role <role>              implementer | fixer | reviewer
  --tier <tier>              Model tier: low (default) | high
  --implementer <route>      Implementer route, <provider>[:<model>][@<effort>] (provider: claude|agy|codex|pi|host;
                             effort: off|minimal|low|medium|high|xhigh|max)
  --reviewer <route>         Reviewer route
  --has-delegate             Orchestrator delegate_task is available
  --reachable <csv>          Providers reachable via delegate_task (implies --has-delegate)
Flags win over BS_IMPLEMENTER, BS_REVIEWER, BS_IMPLEMENTER_HIGH, and BS_REVIEWER_HIGH in your models.env (`bs models` shows them).
EFFORT is the route's @<effort>, else high.
Prints KEY=value lines: PROVIDER, VIA, MODEL, EFFORT, ON_UNAVAILABLE, NOTE.
  VIA            delegate_task | pending-review
  MODEL          none = dispatch without a model (the provider's default)
  ON_UNAVAILABLE stop | pending-review
Exit: 0 ok, 2 usage or invalid models.env setting, 3 role requires T3 Code (delegate_task) or its provider is unreachable.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_ROLE_NEXT_USAGE = "fix the call (bs role resolve --host <provider> --role <role> ...), then retry"

_MODELS_USAGE = """\
Usage: bs models [--host <provider>] [--host-model <model>] [--reachable <csv>] [--tier <low|high>]
                 [--implementer <route>] [--reviewer <route>]
Shows your model settings (${XDG_CONFIG_HOME:-~/.config}/bootstrap/models.env, read on every run) and, with
--host, the route and effort each role resolves to and where the route came from. Without --reachable, every provider counts as
reachable. Warns about leftover settings bs no longer reads, Pi models that ~/.pi/agent/models.json does not
define, and a reviewer that runs the same route as the work it reviews.
Exit: 0 ok, 2 usage or invalid models.env setting.
On a non-zero exit, the last stderr line is "next: <action>" for the caller."""

_MODELS_NEXT_USAGE = "fix the call (bs models [--host <provider>] ...), then retry"

_VALID_PROVIDERS = set(PROVIDERS) | {"host"}
_VALID_ROLES = ("implementer", "reviewer", "fixer")
_VALID_TIERS = ("low", "high")
_REACHABLE_ALIASES = {
    "claudeAgent": "claude",
    "antigravity": "agy",
    "openai": "codex",
    "codexAgent": "codex",
}
# role -> (flag, low models.env key)
_SLOTS = {
    "implementer": ("--implementer", "BS_IMPLEMENTER"),
    "reviewer": ("--reviewer", "BS_REVIEWER"),
}
_HIGH_KEYS = {
    "implementer": "BS_IMPLEMENTER_HIGH",
    "reviewer": "BS_REVIEWER_HIGH",
}
_DEFAULT_EFFORT = "high"
_EFFORTS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_KEYS = ("BS_IMPLEMENTER", "BS_REVIEWER", "BS_IMPLEMENTER_HIGH", "BS_REVIEWER_HIGH")
_ROUTE_FORM = "<provider>[:<model>][@<effort>]"


def split_effort(value: str) -> tuple[str, str]:
    """Split a trailing `@<effort>` off a route: (route, effort or ""). Any other tail after "@" (a dated model
    `name@20240620`, or `name@latest`) stays part of the model; `bs models` warns when that tail is a plain word."""
    value = value.strip()
    route, sep, tail = value.rpartition("@")
    if sep and tail.strip().lower() in _EFFORTS:
        return route.strip(), tail.strip().lower()
    return value, ""


def _word_tail(value: str) -> str:
    """The plain-word tail after a route's last "@" when it is not an effort (a likely typo), else ""."""
    route, effort = split_effort(value)
    tail = route.rpartition("@")[2].strip() if "@" in route else ""
    return tail if not effort and tail.isalpha() else ""


def parse_route(value: str, where: str, fix: str) -> tuple[str, str, str]:
    """Split `<provider>[:<model>][@<effort>]` into (provider, model, effort); the model may itself contain ":".
    Empty or "none" model -> "none"; no effort -> ""."""
    route, effort = split_effort(value)
    provider, _, model = route.partition(":")
    provider, model = provider.strip(), model.strip()
    if provider not in _VALID_PROVIDERS:
        raise BsError(2, f'bs: {where}="{value}" names unknown provider "{provider}" (expected claude, agy, codex, pi, or host)', fix)
    return provider, model or "none", effort


def parse_tier(value: str, where: str = "--tier") -> str:
    """Validate `--tier` (`low` or `high`; empty defaults to `low`)."""
    t = (value or "").strip().lower() or "low"
    if t not in _VALID_TIERS:
        raise BsError(2, f'bs: {where}="{value}" is unknown (expected low or high)', f"fix {where} to low or high, then retry")
    return t


def high_reviewer_route() -> str:
    """Return validated BS_REVIEWER_HIGH from models.env, or "" when unset."""
    models, sources = load_models()
    raw = models.get("BS_REVIEWER_HIGH", "").strip()
    if not raw:
        return ""
    src = sources.get("BS_REVIEWER_HIGH", "models.env")
    parse_route(raw, f"BS_REVIEWER_HIGH in {src}", f"fix BS_REVIEWER_HIGH in {src} as {_ROUTE_FORM}, then retry")
    return raw


def _route(
    host: str,
    role: str,
    host_model: str = "",
    flags: dict[str, str] | None = None,
    has_delegate: bool = False,
    reachable_csv: str = "",
    tier: str = "low",
) -> tuple[dict[str, str], str]:
    """Resolve a role's route; also returns where it came from (a flag, a models.env key, or "host")."""
    if not host or host not in _VALID_PROVIDERS or role not in _VALID_ROLES:
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
    tier = parse_tier(tier)
    flags = flags or {}
    models, sources = load_models()
    if reachable_csv:
        has_delegate = True

    def env_slot(key: str) -> tuple[str, str, str, str]:
        if models.get(key, "").strip():
            src = sources.get(key, "models.env")
            return (*parse_route(models[key], f"{key} in {src}", f"fix {key} in {src} as {_ROUTE_FORM}, then retry"), key)
        return "", "", "", ""

    def slot(name: str) -> tuple[str, str, str, str]:
        """(provider, model, effort, source) for one role slot: its flag, else high key (when tier=high), else low key."""
        flag, key = _SLOTS[name]
        if flags.get(name):
            return (*parse_route(flags[name], flag, f"fix {flag} as {_ROUTE_FORM}, then retry"), flag)
        if tier == "high" and name in _HIGH_KEYS:
            res = env_slot(_HIGH_KEYS[name])
            if res[0]:
                return res
        return env_slot(key)

    if role == "fixer":
        # Fixer follows the active tier's implementer (provider and model, never its effort).
        provider, model, _, source = slot("implementer")
        effort = ""
        source = f"{source} (implementer)" if source else ""
    else:
        provider, model, effort, source = slot(role)
    if not provider:
        provider, model, source = host, "none", "host"
    effort = effort or _DEFAULT_EFFORT
    # "host" means the host tool; a route without a model on the host runs its current model.
    if provider == "host":
        provider = host
    if model == "none" and provider == host and host_model:
        model = host_model

    reachable: set[str] | None = None
    if has_delegate and reachable_csv:
        reachable = {_REACHABLE_ALIASES.get(item, item) for item in ("".join(r.split()) for r in reachable_csv.split(",")) if item}

    def reaches(p: str) -> bool:
        return has_delegate and (p in PROVIDERS if reachable is None else p in reachable)

    is_reviewer = role == "reviewer"
    if not reaches(provider):
        # A reviewer nobody forced on this run pauses the run for review; writers and a flagged reviewer stop it.
        if is_reviewer and not source.startswith("--"):
            why = f"{provider} ({source}) is not reachable via delegate_task" if has_delegate else "orchestrated review requires T3 Code (delegate_task)"
            return {
                "PROVIDER": provider,
                "VIA": "pending-review",
                "MODEL": "none",
                "EFFORT": "none",
                "ON_UNAVAILABLE": "pending-review",
                "NOTE": f"{why}; report PENDING_REVIEW",
            }, source
        if not has_delegate:
            raise BsError(
                3,
                f"bs role resolve: orchestrated role '{role}' requires T3 Code (delegate_task)",
                "stop and report that orchestrated workflows require T3 Code (delegate_task); use /bs-task or /bs-probe for local inline work",
            )
        change = f", or change {source.split()[0]} in your models.env" if source.startswith("BS_") else ""
        raise BsError(
            3,
            f"bs role resolve: {provider} ({source}) is not reachable via delegate_task",
            f"stop and report that {provider} is unavailable via delegate_task; never substitute another provider silently{change}",
        )

    return {
        "PROVIDER": provider,
        "VIA": "delegate_task",
        "MODEL": model,
        "EFFORT": effort,
        "ON_UNAVAILABLE": "pending-review" if is_reviewer else "stop",
        "NOTE": "none",
    }, source


def resolve_role_spec(
    host: str,
    role: str,
    host_model: str = "",
    implementer: str = "",
    reviewer: str = "",
    tier: str = "low",
    has_delegate: bool = False,
    reachable_csv: str = "",
) -> dict[str, str]:
    """Compute provider, dispatch mechanism, model, effort, and fallback policy for a role."""
    flags = {
        "implementer": implementer,
        "reviewer": reviewer,
    }
    route, _ = _route(host, role, host_model, flags, has_delegate, reachable_csv, tier=tier)
    return route


def _pi_catalog() -> tuple[str, dict[str, list[str]]]:
    """Custom providers and model ids from Pi's ~/.pi/agent/models.json ({} when absent or unreadable)."""
    path = os.path.join(os.path.expanduser("~"), ".pi", "agent", "models.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return path, {}
    providers = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(providers, dict):
        return path, {}
    return path, {
        name: [str(m["id"]) for m in spec.get("models") or [] if isinstance(m, dict) and m.get("id")]
        for name, spec in providers.items()
        if isinstance(spec, dict)
    }


def model_warnings(
    models: dict[str, str],
    routes: dict[str, dict[str, str]] | None = None,
    high_routes: dict[str, dict[str, str]] | None = None,
    tier: str = "low",
) -> list[str]:
    """Warnings about the user's settings: keys bs no longer reads, Pi models Pi does not define, and a reviewer
    on the same route as the work it reviews. Pi's built-in providers are not in its models.json, so only models
    of the custom providers listed there are checked."""
    routes = routes or {}
    high_routes = high_routes or {}
    warnings = [
        f"{key} is no longer read: name the model in BS_IMPLEMENTER, BS_REVIEWER, BS_IMPLEMENTER_HIGH, or BS_REVIEWER_HIGH instead"
        for key in sorted(models)
        if key.startswith("BS_") and key not in _KEYS
    ]

    path, catalog = _pi_catalog()
    warnings += [
        f'{key} "{models[key].strip()}": "@{_word_tail(models[key])}" is not an effort ({", ".join(_EFFORTS)}), '
        "so it is read as part of the model name"
        for key in _KEYS
        if _word_tail(models.get(key, ""))
    ]

    candidates = [(key, split_effort(models.get(key, ""))[0]) for key in _KEYS]
    candidates += [(f"{role} route", f"{r['PROVIDER']}:{r['MODEL']}") for role, r in routes.items() if "MODEL" in r]
    candidates += [(f"high {role} route", f"{r['PROVIDER']}:{r['MODEL']}") for role, r in high_routes.items() if "MODEL" in r]
    seen: set[str] = set()
    for label, value in candidates:
        provider, _, model = value.partition(":")
        model = model.strip()
        prefix, sep, model_id = model.partition("/")
        if provider.strip() != "pi" or not sep or model in seen or prefix not in catalog or model_id in catalog[prefix]:
            continue
        seen.add(model)
        have = ", ".join(catalog[prefix]) or "none"
        warnings.append(f'{label} "{value}": Pi provider "{prefix}" has no model "{model_id}" in {path} (it has: {have})')

    reviewer = routes.get("reviewer", {})
    impl = routes.get("implementer", {})
    if reviewer.get("VIA") == impl.get("VIA") == "delegate_task" and (reviewer["PROVIDER"], reviewer["MODEL"]) == (impl["PROVIDER"], impl["MODEL"]):
        rev_key = "BS_REVIEWER_HIGH" if tier == "high" else "BS_REVIEWER"
        warnings.append(
            f"reviewer and implementer both run {impl['PROVIDER']}:{impl['MODEL']}: work is reviewed by the model "
            f"that wrote it (fresh context, no second opinion); set {rev_key} to another model"
        )
    hi_rev = high_routes.get("reviewer", {})
    hi_impl = high_routes.get("implementer", {})
    if hi_rev.get("VIA") == hi_impl.get("VIA") == "delegate_task" and (hi_rev["PROVIDER"], hi_rev["MODEL"]) == (hi_impl["PROVIDER"], hi_impl["MODEL"]):
        warnings.append(
            f"high-tier reviewer and implementer both run {hi_impl['PROVIDER']}:{hi_impl['MODEL']}: high-tier work is reviewed by the model "
            "that wrote it (fresh context, no second opinion); set BS_REVIEWER_HIGH to another model"
        )
    return warnings


def _role_parser(usage: str, next_usage: str, prefix: str = "") -> BsParser:
    parser = BsParser(usage, next_usage, prefix=prefix)
    for flag in ("--host", "--host-model", "--tier", "--implementer", "--reviewer", "--reachable"):
        parser.add_argument(flag, default="")
    return parser


def cmd_role(args: list[str], json_mode: bool = False) -> int:
    if not args or args[0] != "resolve":
        raise BsError(2, _ROLE_USAGE, _ROLE_NEXT_USAGE)
    parser = _role_parser(_ROLE_USAGE, _ROLE_NEXT_USAGE)
    parser.add_argument("--role", default="")
    parser.add_argument("--has-delegate", action="store_true")
    opts, _ = parser.parse(args[1:])

    res = resolve_role_spec(
        host=opts.host,
        role=opts.role,
        host_model=opts.host_model,
        implementer=opts.implementer,
        reviewer=opts.reviewer,
        tier=opts.tier or "low",
        has_delegate=opts.has_delegate,
        reachable_csv=opts.reachable,
    )
    if json_mode:
        print_json(res)
    else:
        print("\n".join(f"{k}={v}" for k, v in res.items()))
    return 0


def cmd_models(args: list[str], json_mode: bool = False) -> int:
    opts, _ = _role_parser(_MODELS_USAGE, _MODELS_NEXT_USAGE, prefix="bs models").parse(args)
    if opts.host and opts.host not in _VALID_PROVIDERS:
        raise BsError(2, f"bs models: unknown --host {opts.host}\n{_MODELS_USAGE}", _MODELS_NEXT_USAGE)
    tier = parse_tier(opts.tier)

    models, sources = load_models()
    for key in _KEYS:
        if models.get(key, "").strip():
            src = sources.get(key, "models.env")
            parse_route(models[key], f"{key} in {src}", f"fix {key} in {src} as {_ROUTE_FORM}, then retry")

    routes: dict[str, dict[str, str]] = {}
    high_routes: dict[str, dict[str, str]] = {}
    reachable = opts.reachable or ",".join(PROVIDERS)
    has_high_keys = bool(models.get("BS_IMPLEMENTER_HIGH", "").strip() or models.get("BS_REVIEWER_HIGH", "").strip())
    if opts.host:
        flags = {
            "implementer": opts.implementer,
            "reviewer": opts.reviewer,
        }
        for role in _VALID_ROLES:
            try:
                route, source = _route(opts.host, role, opts.host_model, flags, True, reachable, tier=tier)
                routes[role] = {**route, "FROM": source}
            except BsError as err:
                if err.code != 3:
                    raise
                routes[role] = {"ERROR": err.message}
        if tier == "low" and has_high_keys:
            for role in _VALID_ROLES:
                try:
                    # Preview high tier without low-tier CLI overrides (matching exec's final_review).
                    route, source = _route(opts.host, role, opts.host_model, {}, True, reachable, tier="high")
                    high_routes[role] = {**route, "FROM": source}
                except BsError as err:
                    if err.code != 3:
                        raise
                    high_routes[role] = {"ERROR": err.message}
    warnings = model_warnings(models, routes, high_routes, tier=tier)

    settings = {key: models.get(key, "") for key in _KEYS}
    files = sorted(set(sources.values()))
    if json_mode:
        payload: dict[str, object] = {"files": files, "tier": tier, "settings": settings, "routes": routes, "warnings": warnings}
        if high_routes:
            payload["high_routes"] = high_routes
        print_json(payload)
        return 0

    print(f"Settings ({', '.join(files) or f'{user_models_env()}, not created yet'}):")
    for key, value in settings.items():
        print(f"  {key:<20}  {value or '(unset)'}")
    if routes:
        print(f"Roles (host {opts.host}, tier {tier}; reachable: {reachable}):")
        for role, r in routes.items():
            if "ERROR" in r:
                print(f"  {role:<11}  {r['ERROR']}")
            else:
                note = "" if r["NOTE"] == "none" else f"  note: {r['NOTE']}"
                print(f"  {role:<11}  {r['PROVIDER']}:{r['MODEL']}  effort {r['EFFORT']}  (from {r['FROM']}){note}")
        if high_routes:
            print("High tier (--tier high / end-of-plan final review):")
            for role, r in high_routes.items():
                if "ERROR" in r:
                    print(f"  {role:<11}  {r['ERROR']}")
                else:
                    note = "" if r["NOTE"] == "none" else f"  note: {r['NOTE']}"
                    print(f"  {role:<11}  {r['PROVIDER']}:{r['MODEL']}  effort {r['EFFORT']}  (from {r['FROM']}){note}")
    else:
        print("Pass --host <provider> to see each role's route.")
    for warning in warnings:
        print(f"warning: {warning}")
    return 0
