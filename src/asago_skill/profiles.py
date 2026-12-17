"""Model profiles: validation, harness discovery and secret-safe profile writing.

Everything here is data in, data out. A profile secret (`api_key`, `headers`) is read only to
be written back into the profiles file or to be exported into a child process environment. It
never reaches a return value that a command prints.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import sys
import tempfile
import tomllib
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import yaml

from .doctor import approved_families, family_approved
from .workspace import (
    ADAPTIVE_KEY_ENV,
    BI_ENCODER_ENV,
    CROSS_ENCODER_ENV,
    InputError,
    format_retrieval_models,
    profile_model,
    profiles_file_problem,
    read_profile_entry,
    retrieval_models,
    wrapped_profiles_problem,
)

UNUSED_KEY = "unused"
DERIVE_FAMILY = "@derive"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DEFAULT_PROFILES = Path("~/.config/asago/profiles.yaml")
# Under the home directory.
KNOWN_PROFILE_FILES = (
    Path(".config/asago/profiles.yaml"),
    Path(".config/asago-scenario-generator/live-profiles.yaml"),
)
APPROVED_ENV = "ASAGO_STPA_APPROVED_PROFILES"
LOCAL_TIMEOUT = 0.8
LOCAL_ENDPOINTS = (
    ("ollama", "http://127.0.0.1:11434/v1"),
    ("vllm", "http://127.0.0.1:8000/v1"),
)

# model-profile-v1, as asago-stpa's ModelProfile reads it. A kind says how to check a field.
_TEXT, _INT1, _INT0, _NUM0, _UNIT, _POS, _BOOL = (
    "text",
    "int1",
    "int0",
    "num0",
    "unit",
    "pos",
    "bool",
)
FIELD_KINDS: dict[str, str] = {
    "base_url": _TEXT,
    "model": _TEXT,
    "api_key": _TEXT,
    "context_window": _INT1,
    "safety_margin": _INT0,
    "max_completion_tokens": _INT1,
    "temperature": _NUM0,
    "top_p": _UNIT,
    "top_k": _INT1,
    "repetition_penalty": _POS,
    "seed": _INT0,
    "headers": "headers",
    "enable_thinking": _BOOL,
    "use_guided_decoding": _BOOL,
    "timeout": _POS,
    "reasoning_effort": _TEXT,
    "service_tier": _TEXT,
    "service_tier_fallback": _TEXT,
    "sampling_controls": _BOOL,
    "strict_json_schema": "false_only",
    "json_schema_strict": _BOOL,
    "stop": "stop",
    "stream": _BOOL,
    "structured_mode": "mode",
}
REQUIRED_FIELDS = ("base_url", "model", "api_key")
ALLOWED_FIELDS = frozenset(FIELD_KINDS)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _field_ok(kind: str, value: Any) -> bool:
    checks: dict[str, Callable[[Any], bool]] = {
        _TEXT: lambda v: isinstance(v, str) and bool(v.strip()),
        _INT1: lambda v: _is_int(v) and v >= 1,
        _INT0: lambda v: _is_int(v) and v >= 0,
        _NUM0: lambda v: _is_num(v) and v >= 0,
        _UNIT: lambda v: _is_num(v) and 0 <= v <= 1,
        _POS: lambda v: _is_num(v) and v > 0,
        _BOOL: lambda v: isinstance(v, bool),
        "false_only": lambda v: v is False,
        "mode": lambda v: v in ("single", "reason_then_extract"),
        "stop": lambda v: (
            isinstance(v, list) and len(v) <= 4 and all(isinstance(s, str) and s for s in v)
        ),
        "headers": lambda v: (
            isinstance(v, Mapping)
            and all(isinstance(k, str) and k.strip() and isinstance(x, str) for k, x in v.items())
        ),
    }
    return checks[kind](value)


def profile_problems(entry: Mapping[str, Any]) -> list[str]:
    """What is wrong with a profile entry. Names fields only, never a value."""
    problems = [
        f"unknown field: {key}" for key in sorted(map(str, entry)) if key not in ALLOWED_FIELDS
    ]
    present = {k: v for k, v in entry.items() if v is not None}
    problems += [f"missing field: {key}" for key in REQUIRED_FIELDS if key not in present]
    for key, value in present.items():
        kind = FIELD_KINDS.get(str(key))
        if kind and not _field_ok(kind, value):
            problems.append(f"invalid field: {key}")
    return problems


def safe_url(url: Any) -> str | None:
    """A URL without user info, query or fragment, which is where a credential could sit."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        if parts.port:
            host = f"{host}:{parts.port}"
    except ValueError:
        return None
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def url_problem(url: str) -> str | None:
    try:
        parts = urlsplit(url.strip())
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        return "invalid field: base_url"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "invalid field: base_url (needs an http(s) URL with a host)"
    if parts.username or parts.password or parts.query or parts.fragment:
        return "invalid field: base_url (no user info, query or fragment)"
    return None


# ---- reading profile files ------------------------------------------------------------------


def load_profile_table(path: Path) -> dict[str, dict] | None:
    """The top-level profiles of a YAML file, or None if unreadable. A `profiles:` wrapper
    yields none: see `wrapped_profiles_problem`."""
    try:
        data = yaml.safe_load(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        return None
    if wrapped_profiles_problem(data):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def profile_summary(
    name: str, entry: Mapping[str, Any], source: Path, families: list[str] | None
) -> dict:
    key = entry.get("api_key")
    has_key = isinstance(key, str) and bool(key.strip()) and key.strip() != UNUSED_KEY
    problems = profile_problems(entry)
    return {
        "name": name,
        "source_file": str(source),
        "model": entry.get("model") if isinstance(entry.get("model"), str) else None,
        "base_url": safe_url(entry.get("base_url")),
        "has_api_key": has_key,
        "context_window": entry.get("context_window"),
        "max_completion_tokens": entry.get("max_completion_tokens"),
        "valid": not problems,
        "problems": problems,
        "family_approved": None if families is None else family_approved(name, families),
    }


def default_approved_path(env: Mapping[str, str], home: Path) -> Path:
    """asago-stpa's lookup order, without the option: env var, XDG, then ~/.config."""
    if env.get(APPROVED_ENV):
        return Path(env[APPROVED_ENV]).expanduser()
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else home / ".config"
    return base / "asago-stpa" / "approved-profiles.toml"


# ---- harness discovery ----------------------------------------------------------------------

# (candidate name, key variable, base-url variable, default base url, model variable)
ENV_PROVIDERS: tuple[tuple[str, str, str | None, str | None, str | None], ...] = (
    ("openai", "OPENAI_API_KEY", "OPENAI_BASE_URL", "https://api.openai.com/v1", None),
    (
        "policy-mapper",
        "POLICY_MAPPER_API_KEY",
        "POLICY_MAPPER_BASE_URL",
        None,
        "POLICY_MAPPER_MODEL",
    ),
    ("openrouter", "OPENROUTER_API_KEY", None, "https://openrouter.ai/api/v1", None),
    (
        "gemini",
        "GEMINI_API_KEY",
        None,
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        None,
    ),
    ("rits", "RITS_API_KEY", None, None, None),
    ("anthropic", "ANTHROPIC_API_KEY", None, None, None),
)
ANTHROPIC_NOTE = (
    "Asago speaks the OpenAI chat API: use an OpenAI-compatible gateway URL for Anthropic models."
)


def _candidate(source: str, **fields: Any) -> dict:
    base = {
        "source": source,
        "file": None,
        "provider": None,
        "model": None,
        "base_url": None,
        "api_key_env": None,
        "key_present": None,
        "note": None,
    }
    return {**base, **fields}


def env_candidates(env: Mapping[str, str]) -> list[dict]:
    """Providers whose key variable is set. Only the variable names and non-secret values."""
    found = []
    for name, key_var, url_var, default_url, model_var in ENV_PROVIDERS:
        if not env.get(key_var):
            continue
        url = safe_url(env.get(url_var)) if url_var and env.get(url_var) else default_url
        model = env.get(model_var) if model_var and env.get(model_var) else None
        found.append(
            _candidate(
                "env",
                provider=name,
                model=model,
                base_url=url,
                api_key_env=key_var,
                key_present=True,
                note=ANTHROPIC_NOTE if name == "anthropic" else None,
            )
        )
    return found


def codex_candidates(data: Mapping[str, Any], path: Path, env: Mapping[str, str]) -> list[dict]:
    provider = data.get("model_provider")
    table = data.get("model_providers")
    entry = table.get(provider) if isinstance(table, dict) and isinstance(provider, str) else None
    entry = entry if isinstance(entry, dict) else {}
    url = safe_url(entry.get("base_url"))
    if url is None and provider == "openai":
        url = "https://api.openai.com/v1"
    key_var = entry.get("env_key") if isinstance(entry.get("env_key"), str) else None
    model = data.get("model") if isinstance(data.get("model"), str) else None
    if not (model or url):
        return []
    return [
        _candidate(
            "codex",
            file=str(path),
            provider=provider if isinstance(provider, str) else None,
            model=model,
            base_url=url,
            api_key_env=key_var,
            key_present=bool(env.get(key_var)) if key_var else None,
        )
    ]


def claude_candidates(data: Mapping[str, Any], path: Path) -> list[dict]:
    """Only `model` and the two base-url variables. No other `env` entry is read."""
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    model = data.get("model") if isinstance(data.get("model"), str) else None
    url = safe_url(env.get("OPENAI_BASE_URL")) or safe_url(env.get("ANTHROPIC_BASE_URL"))
    if not (model or url):
        return []
    return [
        _candidate(
            "claude-code",
            file=str(path),
            provider="anthropic",
            model=model,
            base_url=url,
            note=ANTHROPIC_NOTE,
        )
    ]


def opencode_candidates(data: Mapping[str, Any], path: Path) -> list[dict]:
    providers = data.get("provider") if isinstance(data.get("provider"), dict) else {}
    out = []
    default = data.get("model") if isinstance(data.get("model"), str) else None
    for pid, conf in providers.items():
        conf = conf if isinstance(conf, dict) else {}
        options = conf.get("options") if isinstance(conf.get("options"), dict) else {}
        models = conf.get("models") if isinstance(conf.get("models"), dict) else {}
        listed = sorted(str(m) for m in models)
        url = safe_url(options.get("baseURL"))
        if url or listed:
            out.append(
                _candidate(
                    "opencode",
                    file=str(path),
                    provider=str(pid),
                    base_url=url,
                    model=default.split("/", 1)[1]
                    if default and default.startswith(f"{pid}/")
                    else (listed[0] if listed else None),
                    note=f"models: {', '.join(listed)}" if listed else None,
                )
            )
    if not out and default:
        provider, _, model = default.partition("/")
        out.append(
            _candidate("opencode", file=str(path), provider=provider, model=model or default)
        )
    return out


def _read_data(path: Path, kind: str) -> Mapping[str, Any] | None:
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text) if kind == "toml" else json.loads(text)
    except (OSError, ValueError):  # tomllib's error is a ValueError too
        return None
    return data if isinstance(data, dict) else None


def harness_file_candidates(home: Path, env: Mapping[str, str]) -> list[dict]:
    out: list[dict] = []
    codex = home / ".codex" / "config.toml"
    if (data := _read_data(codex, "toml")) is not None:
        out += codex_candidates(data, codex, env)
    claude = home / ".claude" / "settings.json"
    if (data := _read_data(claude, "json")) is not None:
        out += claude_candidates(data, claude)
    opencode = home / ".config" / "opencode" / "opencode.json"
    if (data := _read_data(opencode, "json")) is not None:
        out += opencode_candidates(data, opencode)
    return out


Fetcher = Callable[[str, float], Any]


def http_get_json(url: str, timeout: float) -> Any:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read(1 << 20))
    except (OSError, ValueError):
        return None


def local_candidates(fetch: Fetcher = http_get_json, timeout: float = LOCAL_TIMEOUT) -> list[dict]:
    out = []
    for name, base in LOCAL_ENDPOINTS:
        data = fetch(f"{base}/models", timeout)
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        ids = [m["id"] for m in rows if isinstance(m, dict) and isinstance(m.get("id"), str)]
        out.append(
            _candidate(
                "local",
                provider=name,
                base_url=base,
                model=ids[0] if ids else None,
                note=f"api_key_mode: unused (--no-api-key); models: {', '.join(ids)}",
            )
            | {"models": ids, "api_key_mode": "unused"}
        )
    return out


def discover(
    *,
    profiles_file: Path | None,
    approved_profiles: Path | None,
    probe_local: bool,
    env: Mapping[str, str],
    home: Path,
    fetch: Fetcher = http_get_json,
) -> dict:
    approved_path = approved_profiles or default_approved_path(env, home)
    families = approved_families(approved_path) if approved_path.is_file() else None
    paths: list[Path] = []
    for candidate in ([profiles_file] if profiles_file else []) + [
        home / p for p in KNOWN_PROFILE_FILES
    ]:
        resolved = Path(candidate).expanduser().resolve()
        if resolved not in paths:
            paths.append(resolved)
    existing: list[dict] = []
    invalid_files: list[dict] = []
    for path in paths:
        if path.is_file() and (problem := profiles_file_problem(path)):
            invalid_files.append({"file": str(path), "problem": problem})
        table = load_profile_table(path) if path.is_file() else None
        for name, entry in (table or {}).items():
            existing.append(profile_summary(name, entry, path, families))
    candidates = env_candidates(env) + harness_file_candidates(home, env)
    if probe_local:
        candidates += local_candidates(fetch)
    ready = [p["name"] for p in existing if p["valid"] and p["family_approved"]]
    return {
        "command": "discover-models",
        "status": "ok",
        "exit_code": 0,
        "existing_profiles": existing,
        "invalid_profile_files": invalid_files,
        "harness_candidates": candidates,
        "profile_files_checked": [str(p) for p in paths],
        "approved_profiles": {
            "path": str(approved_path),
            "exists": families is not None,
            "families": families,
        },
        "map_retrieval_models": retrieval_models(env),
        "ready_profiles": ready,
        "has_ready_profile": bool(ready),
        "ready": bool(ready),
    }


def discover_lines(result: dict) -> list[str]:
    lines = ["existing profiles:"]
    for p in result["existing_profiles"]:
        flag = {True: "approved", False: "NOT approved", None: "approval unknown"}[
            p["family_approved"]
        ]
        lines.append(
            f"  {p['name']}: model={p['model']} base_url={p['base_url']} "
            f"key={'yes' if p['has_api_key'] else 'no'} {flag}"
            + ("" if p["valid"] else f" INVALID ({', '.join(p['problems'])})")
            + f"  [{p['source_file']}]"
        )
    if not result["existing_profiles"]:
        lines.append("  (none)")
    lines += [f"INVALID profiles file: {i['problem']}" for i in result["invalid_profile_files"]]
    lines.append("harness and environment candidates (names only, no secrets):")
    for c in result["harness_candidates"]:
        key = f" key_env={c['api_key_env']}" if c["api_key_env"] else ""
        present = "" if c["key_present"] is None else f" key_set={c['key_present']}"
        lines.append(
            f"  {c['source']}/{c['provider']}: model={c['model']} base_url={c['base_url']}"
            f"{key}{present}" + (f"  ({c['note']})" if c["note"] else "")
        )
    if not result["harness_candidates"]:
        lines.append("  (none)")
    approved = result["approved_profiles"]
    lines.append(
        f"approved-profiles: {approved['path']} "
        + (f"families={approved['families']}" if approved["exists"] else "(missing or unreadable)")
    )
    retrieval = result.get("map_retrieval_models")
    if retrieval:
        lines.append(
            "map retrieval (Stage 1): "
            + format_retrieval_models(retrieval)
            + f"  [override: {BI_ENCODER_ENV}, {CROSS_ENCODER_ENV}]"
        )
    lines.append(
        "ready: "
        + (", ".join(result["ready_profiles"]) if result["ready"] else "no usable approved profile")
    )
    return lines


# ---- writing profiles -----------------------------------------------------------------------


def ensure_private_dir(path: Path) -> None:
    """Create `path` and any missing parents with mode 0700. Existing directories keep theirs."""
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def derive_family(name: str) -> str:
    return name.split("-", 1)[0]


def render_approved(families: list[str], two_step: list[str]) -> str:
    def block(key: str, values: list[str]) -> str:
        return f"{key} = [\n" + "".join(f"  {json.dumps(v)},\n" for v in values) + "]\n"

    return block("families", families) + (block("two_step", two_step) if two_step else "")


def add_family(path: Path, family: str) -> bool:
    """Add `family` to an approved-profiles file, keeping every entry. False if already there."""
    if not family or any(ch.isspace() for ch in family):
        raise InputError("a family is a non-empty string without whitespace")
    families: list[str] = []
    two_step: list[str] = []
    if path.exists():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise InputError(
                f"{path} is not valid TOML; fix it by hand, it was not changed"
            ) from None
        families = data.get("families")
        two_step = data.get("two_step", [])
        extra = set(data) - {"families", "two_step"}
        if (
            not (
                isinstance(families, list)
                and isinstance(two_step, list)
                and all(isinstance(f, str) for f in [*families, *two_step])
            )
            or extra
        ):
            raise InputError(f"{path} is not a valid approved-profiles file; it was not changed")
    if family in families:
        return False
    atomic_write(path, render_approved([*families, family], two_step))
    return True


def validate_new_profile(name: str, entry: Mapping[str, Any]) -> None:
    if not NAME_RE.match(name):
        raise InputError("profile name: letters, digits, '.', '_' and '-', starting alphanumeric")
    problems = profile_problems(entry)
    if "base_url" in entry and isinstance(entry["base_url"], str) and not problems:
        if problem := url_problem(entry["base_url"]):
            problems.append(problem)
    if problems:
        raise InputError("profile is not valid: " + "; ".join(problems))


LIMIT_FIELDS = ("context_window", "max_completion_tokens")


def limit_warnings(name: str, entry: Mapping[str, Any]) -> list[str]:
    """Warn about missing token limits: asago-artifact-generator then assumes a 32768 window."""
    missing = [f for f in LIMIT_FIELDS if entry.get(f) is None]
    if not missing:
        return []
    return [
        f"profile {name!r} has no {' or '.join(missing)}: the artifact generator falls back to "
        "context_window=32768 and drops scenarios with prompt_overflow on long-context models "
        "(exported: 0). Re-run with --overwrite --context-window N --max-completion-tokens M."
    ]


def limits_fix(name: str, entry: Mapping[str, Any], profiles_file: str | Path | None) -> str:
    """The configure-profile line that sets both limits. Names and non-secret values only."""
    parts = ["asago-skill configure-profile --overwrite", f"--name {shlex.quote(name)}"]
    if url := safe_url(entry.get("base_url")):
        parts.append(f"--base-url {shlex.quote(url)}")
    if isinstance(entry.get("model"), str):
        parts.append(f"--model {shlex.quote(entry['model'])}")
    parts.append("--api-key-env <KEY_VAR>")
    if profiles_file:
        parts.append(f"--profiles-file {shlex.quote(str(profiles_file))}")
    cw, mt = (entry.get(f) for f in LIMIT_FIELDS)
    parts.append(f"--context-window {cw if cw is not None else '<N>'}")
    parts.append(f"--max-completion-tokens {mt if mt is not None else '<M>'}")
    return " ".join(parts)


def configure_profile(
    *,
    name: str,
    base_url: str,
    model: str,
    api_key_env: str | None,
    no_api_key: bool,
    context_window: int | None,
    max_completion_tokens: int | None,
    profiles_file: Path,
    approve_family: str | None,
    approved_profiles: Path | None,
    overwrite: bool,
    env: Mapping[str, str],
    home: Path,
) -> dict:
    if bool(api_key_env) == no_api_key:
        raise InputError("pass exactly one of --api-key-env VAR or --no-api-key")
    if api_key_env:
        if not (env.get(api_key_env) or "").strip():
            raise InputError(f"environment variable {api_key_env} is not set or is blank")
        key = env[api_key_env]
    else:
        key = UNUSED_KEY
    entry = {
        "base_url": base_url.strip(),
        "model": model.strip(),
        "api_key": key,
        **{
            k: v
            for k, v in (
                ("context_window", context_window),
                ("max_completion_tokens", max_completion_tokens),
            )
            if v is not None
        },
    }
    validate_new_profile(name, entry)
    path = profiles_file.expanduser()
    data: dict = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            raise InputError(f"{path} is not readable YAML; it was not changed") from None
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise InputError(f"{path} is not a mapping of profiles; it was not changed")
        if problem := wrapped_profiles_problem(loaded, path):
            raise InputError(f"{problem} It was not changed.")
        data = loaded
    table = data
    if name in table and not overwrite:
        raise InputError(
            f"profile {name!r} already exists in {path}; pass --overwrite to replace it"
        )
    approved_path = (approved_profiles or default_approved_path(env, home)).expanduser()
    family = None
    if approve_family is not None:
        family = derive_family(name) if approve_family == DERIVE_FAMILY else approve_family
        if not family_approved(name, [family]):
            raise InputError(f"profile {name!r} is not covered by family {family!r}")
    table[name] = entry
    atomic_write(path, yaml.safe_dump(data, sort_keys=False))
    added = add_family(approved_path, family) if family else False
    warnings = limit_warnings(name, entry)
    return {
        "command": "configure-profile",
        "status": "ok",
        "exit_code": 0,
        "name": name,
        "model": entry["model"],
        "base_url": safe_url(entry["base_url"]),
        "context_window": context_window,
        "max_completion_tokens": max_completion_tokens,
        "profiles_file": str(path),
        "approved_profiles": str(approved_path) if family else None,
        "approved_family": family,
        "family_added": added,
        "api_key_source": f"env:{api_key_env}" if api_key_env else "unused",
        "warnings": warnings,
    }


# ---- per-job assignments and exports --------------------------------------------------------

MAP_VARS = ("POLICY_MAPPER_BASE_URL", "POLICY_MAPPER_MODEL", "POLICY_MAPPER_API_KEY")
TARGET_VARS = ("OPENAI_BASE_URL", "MODEL_ID", "OPENAI_API_KEY")
_FIELDS = ("base_url", "model", "api_key")
EXPORT_TARGETS = {"map": MAP_VARS, "target": TARGET_VARS}
MAP_REASONING_EFFORT_ENV = "POLICY_MAPPER_REASONING_EFFORT"


def _map_reasoning_effort(entry: Mapping[str, Any], variables: tuple[str, ...]) -> str | None:
    """The profile's reasoning_effort for the policy-mapper variables, if non-blank."""
    value = entry.get("reasoning_effort")
    if variables == MAP_VARS and isinstance(value, str) and value.strip():
        return value.strip()
    return None


def skill_command() -> str:
    """How a shell line should call asago-skill: the console script next to this Python."""
    script = Path(sys.executable).parent / "asago-skill"
    return shlex.quote(str(script)) if script.exists() else "asago-skill"


def export_command(profiles_file: str | Path, name: str, kind: str) -> str:
    """A shell line that exports a profile into environment variables without printing them."""
    path = Path(profiles_file).expanduser().resolve()
    return (
        f'eval "$({skill_command()} export-env --profiles-file {shlex.quote(str(path))} '
        f'--profile {shlex.quote(name)} --for {kind})"'
    )


def export_env_lines(profiles_file: str | Path, name: str, kind: str) -> list[str]:
    """POSIX `export VAR=value` lines for a profile. The only output that carries a secret."""
    if kind not in EXPORT_TARGETS:
        raise InputError("--for must be target or map")
    if problem := profiles_file_problem(profiles_file):
        raise InputError(problem)
    entry = read_profile_entry(Path(profiles_file), name)
    if entry is None:
        raise InputError(f"profile {name!r} is not defined in {profiles_file}")
    lines = []
    for field, var in zip(_FIELDS, EXPORT_TARGETS[kind], strict=True):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise InputError(f"profile {name!r} has no usable {field}")
        lines.append(f"export {var}={shlex.quote(value)}")
    lines = [lines[0], lines[2], lines[1]]  # base url, key, model
    # Garak's openai.OpenAICompatible adaptive attacker reads its key from this variable.
    lines.append(f"export {ADAPTIVE_KEY_ENV}={shlex.quote(entry['api_key'])}")
    if effort := _map_reasoning_effort(entry, EXPORT_TARGETS[kind]):
        lines.append(f"export {MAP_REASONING_EFFORT_ENV}={shlex.quote(effort)}")
    return lines


def profile_env(
    profiles_file: str | Path,
    name: str,
    variables: tuple[str, ...],
    env: Mapping[str, str],
    *,
    override: bool,
) -> dict[str, str]:
    """Environment entries for a child process. Variables already set are kept unless `override`."""
    entry = read_profile_entry(Path(profiles_file), name)
    if entry is None:
        raise InputError(f"profile {name!r} is not defined in {profiles_file}")
    out = {}
    for field, var in zip(_FIELDS, variables, strict=True):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise InputError(f"profile {name!r} has no usable {field}")
        if override or not env.get(var):
            out[var] = value
    effort = _map_reasoning_effort(entry, variables)
    if effort and (override or not env.get(MAP_REASONING_EFFORT_ENV)):
        out[MAP_REASONING_EFFORT_ENV] = effort
    return out


def assignments(
    names: Mapping[str, str | None],
    model_id: str | None,
    profiles_file: str | Path | None,
    *,
    built: bool,
    defaulted: bool,
) -> tuple[dict, dict]:
    """(model_assignments, models): profile name and model id of each job."""
    target = names.get("target") if built else None
    jobs = {
        "map": names.get("map"),
        "analyse": names.get("analyse"),
        "generate": names.get("generate"),
        "author": names.get("author"),
        "target": target,
    }
    models = {job: profile_model(profiles_file, name) for job, name in jobs.items()}
    if built:
        models["target"] = model_id or models["target"]
    return (
        {**jobs, "target_defaulted_to_pipeline": bool(built and defaulted)},
        models,
    )


def export_plan(
    assigned: Mapping[str, Any], models: Mapping[str, Any], profiles_file: str | None
) -> tuple[dict[str, str], list[str]]:
    """Non-echoing export commands for the map and target profiles, and notes about them."""
    exports: dict[str, str] = {}
    notes: list[str] = []
    if not profiles_file:
        return exports, notes
    if assigned.get("map"):
        exports["map"] = export_command(profiles_file, assigned["map"], "map")
    if assigned.get("target"):
        exports["target"] = export_command(profiles_file, assigned["target"], "target")
    pipeline = {models.get(j) for j in ("map", "analyse", "generate", "author")} - {None}
    target_model = models.get("target")
    if target_model and pipeline and pipeline != {target_model}:
        notes.append(
            f"the target model ({target_model}) differs from the pipeline model(s) "
            f"({', '.join(sorted(pipeline))}): export the map and target variables separately."
        )
    return exports, notes
