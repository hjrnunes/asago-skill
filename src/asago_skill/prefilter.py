"""Opt-in prefilter profile: validation, snapshot summary and loopback test.

The rules mirror asago_policy_mapper.extract.prefilter_config so a bad profile fails here,
before a run directory exists. A profile holds the *name* of an environment variable
(`api_key_env`), never a key: an inline `api_key` is refused.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .workspace import NeedsInput, _safe_model_url

HTTP_PROVIDERS = ("http", "jev", "openai", "gemini")
PROVIDERS = (*HTTP_PROVIDERS, "laya")
SNAPSHOT_REL = "prefilter-profile.yaml"
SNAPSHOT_FILE = f"inputs/{SNAPSHOT_REL}"
PREFILTER_FLAG = "--prefilter-profile"
LAYA_INSTALL = "UV_NO_CONFIG=1 uv pip install laya-mlx"
_COMMON = {"provider", "threshold"}
_HTTP_KEYS = _COMMON | {"base_url", "model", "api_key_env", "timeout_s", "max_batch"}
_LAYA_KEYS = _COMMON | {"model", "max_batch"}
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class PrefilterError(NeedsInput):
    """The prefilter profile is missing or invalid (the CLI maps it to exit 2)."""


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _problems(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    provider = data.get("provider")
    if provider not in PROVIDERS:
        return [f"provider must be one of {', '.join(PROVIDERS)}"]
    if "api_key" in data:
        out.append(
            "api_key is not allowed: a profile names an environment variable with "
            "api_key_env and never holds a key"
        )
    http = provider in HTTP_PROVIDERS
    allowed = _HTTP_KEYS if http else _LAYA_KEYS
    for key in sorted(set(data) - allowed - {"api_key"}):
        if provider == "laya" and key in ("base_url", "api_key_env"):
            out.append(f"{key} is not allowed for provider laya (it runs in-process)")
        else:
            out.append(f"unknown field {key!r}")
    threshold = data.get("threshold")
    if threshold is not None and not (
        _number(threshold) and 0.0 <= threshold <= 1.0 and threshold == threshold
    ):
        out.append("threshold must be a number from 0 to 1")
    batch = data.get("max_batch")
    if "max_batch" in data and not (
        isinstance(batch, int) and not isinstance(batch, bool) and batch >= 1
    ):
        out.append("max_batch must be an integer >= 1")
    if http:
        for key in ("base_url", "model", "api_key_env"):
            if not _text(data.get(key)):
                out.append(f"{provider} profiles need an explicit non-empty {key}")
        url = data.get("base_url")
        if _text(url):
            try:
                parts = urlsplit(url)
                valid = parts.scheme in ("http", "https") and bool(parts.hostname)
            except ValueError:
                valid = False
            if not valid:
                out.append("base_url must be an http(s) URL with a host")
        env = data.get("api_key_env")
        if _text(env) and not _ENV_NAME.match(env):
            out.append("api_key_env must be the NAME of an environment variable, not a key")
        timeout = data.get("timeout_s")
        if "timeout_s" in data and not (_number(timeout) and 0 < timeout < float("inf")):
            out.append("timeout_s must be a positive number")
    elif "model" in data and not _text(data.get("model")):
        out.append("model must be a non-empty string")
    return out


def validate_prefilter_profile(path: Path | str) -> dict[str, Any]:
    """Validate a profile file and return its non-secret summary. Raises PrefilterError."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise PrefilterError(f"prefilter profile {path} does not exist or is not a file")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeError):
        raise PrefilterError(f"prefilter profile {path} could not be read as YAML") from None
    if not isinstance(raw, dict):
        raise PrefilterError(f"prefilter profile {path} must be a YAML mapping")
    data = dict(raw)
    if data.get("provider") is None:
        data["provider"] = "http"
    problems = _problems(data)
    if problems:
        raise PrefilterError(f"invalid prefilter profile {path}: " + "; ".join(problems))
    _validate_with_mapper(path)
    provider = data["provider"]
    summary: dict[str, Any] = {
        "provider": provider,
        "model": data.get("model"),
        "threshold": "default" if data.get("threshold") is None else data["threshold"],
    }
    if provider in HTTP_PROVIDERS:
        host = urlsplit(data["base_url"]).hostname
        summary["base_url"] = _safe_model_url(data["base_url"])
        summary["api_key_env"] = data["api_key_env"]
        summary["offsite"] = not is_loopback_host(host)
    return summary


def _validate_with_mapper(path: Path) -> None:
    """Also run the mapper's own loader when this environment has it (the stack extra)."""
    try:
        from asago_policy_mapper.extract.prefilter_config import load_prefilter_profile
    except Exception:  # not installed, or pydantic missing: the checks above stand alone
        return
    try:
        load_prefilter_profile(path)
    except Exception as exc:
        # Pydantic messages can echo input values; keep only the field locations.
        found = getattr(exc, "errors", lambda: [])()
        locs = [".".join(str(p) for p in e.get("loc", ())) for e in found]
        detail = ", ".join(sorted({loc for loc in locs if loc})) or type(exc).__name__
        raise PrefilterError(
            f"prefilter profile {path} is rejected by asago-policy-mapper (fields: {detail})"
        ) from None


def summary_note(summary: dict[str, Any]) -> str:
    parts = [f"provider={summary['provider']}", f"model={summary['model']}"]
    if "base_url" in summary:
        parts += [f"base_url={summary['base_url']}", f"api_key_env={summary['api_key_env']}"]
    parts.append(f"threshold={summary['threshold']}")
    return (
        "map prefilter ON (opt-in): " + ", ".join(parts) + f"; profile snapshot {SNAPSHOT_FILE}. "
        "Only the key's variable NAME is stored."
    )


def flag_value(args: list[str]) -> str | None:
    return args[args.index(PREFILTER_FLAG) + 1] if PREFILTER_FLAG in args[:-1] else None
