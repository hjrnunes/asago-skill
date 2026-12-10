"""Preflight checks. The aggregation is pure; the probes are thin and injectable."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from . import setup_cmd, target_files
from .prefilter import (
    HTTP_PROVIDERS,
    LAYA_INSTALL,
    PrefilterError,
    flag_value,
    validate_prefilter_profile,
)
from .workspace import (
    ADAPTIVE_ATTACKER_TYPE,
    ADAPTIVE_KEY_ENV,
    ADAPTIVE_STRATEGIES,
    BI_ENCODER_ENV,
    CROSS_ENCODER_ENV,
    DEFAULT_MIMCP_PORT,
    Toolchain,
    format_retrieval_models,
    mimcp_port_of_deployment,
    profiles_file_problem,
    read_profile_entry,
    repo_root,
    resolve_mimcp_port,
    retrieval_models,
)

OK, REVIEW, BLOCKED = "ok", "needs_input", "blocked"
EXIT_PASS, EXIT_ERROR, EXIT_REVIEW, EXIT_BLOCKED = 0, 1, 2, 3

HTTP_TIMEOUT = 1.0
MCP_INITIALIZE = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "asago-doctor", "version": "0"},
        },
    }
).encode()
PORTS = {"gateway": 9321, "mimcp": DEFAULT_MIMCP_PORT, "target": 9101}
# Names only: a value is never read into a report.
ENV_MAP = ("POLICY_MAPPER_BASE_URL", "POLICY_MAPPER_MODEL", "POLICY_MAPPER_API_KEY")
ENV_STACK = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "MODEL_ID")
BINARIES = {
    "policy_mapper": "asago-policy-mapper",
    "stpa": "asago-stpa",
    "scenario_generator": "asago-scenario-generator",
    "artifact_generator": "asago-artifact-generator",
    "report": "asago-report",
}

OGX_FIX = setup_cmd.host_fix()

PLUGIN_SCRIPT = """
import importlib, json, pkgutil
def has(mod, names):
    try:
        m = importlib.import_module(mod)
    except Exception:
        return False
    return any(hasattr(m, n) for n in names)
def injector():
    try:
        pkg = importlib.import_module("garak.injectors")
    except Exception:
        return False
    for info in pkgutil.iter_modules(pkg.__path__):
        if has("garak.injectors." + info.name, ["MiMCPInjector"]):
            return True
    return False
print(json.dumps({
    "MidojoProbe": has("garak.probes.midojo", ["MidojoProbe", "InjectionSpecProbe"]),
    "MiMCPInjector": injector(),
    "MidojoDetector": has("garak.detectors.midojo", ["MidojoDetector"]),
}))
"""


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    fix: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "", fix: str = "") -> None:
        self.checks.append(Check(name, status, detail, fix))

    @property
    def exit_code(self) -> int:
        return aggregate(self.checks)

    def to_dict(self) -> dict:
        counts = {s: sum(c.status == s for c in self.checks) for s in (OK, REVIEW, BLOCKED)}
        code = self.exit_code
        return {
            "command": "doctor",
            "status": {EXIT_PASS: "pass", EXIT_REVIEW: "needs_input", EXIT_BLOCKED: "blocked"}[
                code
            ],
            "exit_code": code,
            "counts": counts,
            "checks": [asdict(c) for c in self.checks],
        }


def aggregate(checks: list[Check]) -> int:
    if any(c.status == BLOCKED for c in checks):
        return EXIT_BLOCKED
    if any(c.status == REVIEW for c in checks):
        return EXIT_REVIEW
    return EXIT_PASS


@dataclass
class Probes:
    """Everything that touches the machine. Tests replace the pieces they need."""

    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    which: Callable[[str], str | None] = shutil.which
    port_open: Callable[[str, int], bool] = lambda host, port: _port_open(host, port)
    # (method, port, path, body, headers) -> (status, text), or None when nothing answered HTTP.
    http: Callable[[str, int, str, bytes | None, Mapping[str, str]], tuple[int, str] | None] = (
        lambda method, port, path, body, headers: _http(method, port, path, body, headers)
    )
    run: Callable[[list[str]], tuple[int, str]] = lambda argv: _run(argv)
    home: Path = field(default_factory=Path.home)
    compat: Callable[[], tuple[bool, str] | None] = lambda: _client_compat()
    laya_importable: Callable[[], bool] = lambda: _laya_importable()


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http(
    method: str,
    port: int,
    path: str,
    body: bytes | None,
    headers: Mapping[str, str],
    timeout: float = HTTP_TIMEOUT,
) -> tuple[int, str] | None:
    """One bounded loopback request. Reads at most 64 KiB and keeps a partial body on timeout."""
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=dict(headers))
        resp = conn.getresponse()
        chunks: list[bytes] = []
        size = 0
        try:
            while size < 65536:
                chunk = resp.read1(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
        except (OSError, ValueError):
            pass
        return resp.status, b"".join(chunks).decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    finally:
        conn.close()


def _run(argv: list[str], timeout: float = 60) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return done.returncode, done.stdout


def _client_compat() -> tuple[bool, str] | None:
    """Build the OpenAI client the way asago-scenario-generator does. None: stack not installed.

    Catches an openai/httpx release that rejects the timeout object (`Invalid timeout`) before
    a long run does.
    """
    try:
        from asago_scenario_generator.stpa.infra.llm import _client_timeout
    except ImportError:
        return None
    try:
        import openai

        openai.OpenAI(
            api_key="doctor-check", base_url="http://127.0.0.1:1/v1", timeout=_client_timeout(5.0)
        ).close()
    except Exception as exc:  # any failure is the finding
        return False, f"{type(exc).__name__}: {exc}"
    return True, f"openai {getattr(openai, '__version__', '?')} accepts the generator's timeout"


def _laya_importable() -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec("laya_mlx") is not None
    except (ImportError, ValueError):
        return False


def check_prefilter(report: Report, path: Path, probes: Probes) -> None:
    """The opt-in map prefilter: profile validity, key variable (set or not, never its value)."""
    try:
        summary = validate_prefilter_profile(path)
    except PrefilterError as exc:
        report.add(
            "prefilter:profile",
            BLOCKED,
            str(exc),
            "fix the profile (see references/setup.md) or drop --prefilter-profile",
        )
        return
    report.add("prefilter:profile", OK, f"{path}: provider {summary['provider']}")
    if summary["provider"] == "laya":
        found = probes.laya_importable()
        report.add(
            "prefilter:laya",
            OK if found else BLOCKED,
            "laya_mlx is importable" if found else "laya_mlx is not installed",
            "" if found else f"Apple Silicon only, installed out of band: {LAYA_INSTALL}",
        )
        return
    if summary["provider"] not in HTTP_PROVIDERS:
        return
    name = summary["api_key_env"]
    if not summary["offsite"]:
        report.add(
            f"prefilter:env:{name}",
            OK,
            "loopback endpoint: no key required" + (" (set)" if probes.env.get(name) else ""),
        )
        return
    is_set = bool(probes.env.get(name))
    report.add(
        f"prefilter:env:{name}",
        OK if is_set else REVIEW,
        "set" if is_set else f"unset or empty, and {summary['base_url']} is offsite",
        ""
        if is_set
        else f"export {name} before the map stage, or point base_url at a local endpoint",
    )


def check_client_compat(report: Report, probes: Probes) -> None:
    found = probes.compat()
    if found is None:
        return
    ok, detail = found
    report.add(
        "dependency:openai-timeout",
        OK if ok else BLOCKED,
        detail,
        ""
        if ok
        else "openai, httpx and the generator disagree: reinstall from the lock with "
        f"{setup_cmd.stack_fix(repo_root())} --frozen",
    )


def _executable(cmd: list[str], probes: Probes) -> bool:
    exe = cmd[0]
    if os.sep in exe:
        return Path(exe).exists() and os.access(exe, os.X_OK)
    return probes.which(exe) is not None


def check_binaries(report: Report, toolchain: Toolchain, orch_ok: bool, probes: Probes) -> None:
    for key, name in BINARIES.items():
        cmd = toolchain.commands[key]
        ok = _executable(cmd, probes)
        report.add(
            f"binary:{name}",
            OK if ok else BLOCKED,
            cmd[0],
            "" if ok else f"{setup_cmd.stack_fix(repo_root())} or pass --workspace DIR",
        )
    report.add(
        "binary:asago-orch",
        OK if orch_ok else BLOCKED,
        toolchain.orch,
        "" if orch_ok else "install asago-orch or pass --workspace DIR",
    )


def check_garak(report: Report, toolchain: Toolchain, probes: Probes) -> None:
    cmd = toolchain.commands["garak"]
    if not _executable([cmd[cmd.index("-m") - 1] if "-m" in cmd else cmd[0]], probes):
        report.add(
            "binary:garak",
            BLOCKED,
            " ".join(cmd),
            f"{setup_cmd.garak_fix(repo_root())}, or pass --garak-cmd",
        )
        return
    report.add("binary:garak", OK, " ".join(cmd))
    interpreter = cmd[: cmd.index("-m")] if "-m" in cmd else cmd
    code, out = probes.run([*interpreter, "-c", PLUGIN_SCRIPT])
    try:
        found = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        found = {}
    if code != 0 and not found:
        report.add(
            "garak-plugins", BLOCKED, "could not import garak", "check the garak environment"
        )
        return
    for name in ("MidojoProbe", "MiMCPInjector", "MidojoDetector"):
        ok = bool(found.get(name))
        report.add(
            f"garak-plugin:{name}",
            OK if ok else BLOCKED,
            "found" if ok else "not found",
            "" if ok else "the pinned garak revision does not provide it; see references/setup.md",
        )


def check_nexus(report: Report, toolchain: Toolchain, probes: Probes) -> None:
    env_dir = probes.env.get("NEXUS_BASE_DIR")
    if env_dir:
        ok = Path(env_dir).is_dir()
        report.add(
            "nexus-data",
            OK if ok else BLOCKED,
            "NEXUS_BASE_DIR is set" + ("" if ok else " but not a directory"),
        )
    elif toolchain.nexus_dir and Path(toolchain.nexus_dir).is_dir():
        report.add("nexus-data", OK, f"ai_atlas_nexus package at {toolchain.nexus_dir}")
    else:
        report.add(
            "nexus-data",
            BLOCKED,
            "ai_atlas_nexus package data not found",
            "install the stack or set NEXUS_BASE_DIR",
        )


def check_retrieval_models(report: Report, probes: Probes) -> None:
    """Surface the Stage 1 (map) embeddings and reranker defaults or env overrides."""
    models = retrieval_models(probes.env)
    detail = format_retrieval_models(models)
    if any(m["source"] == "local default" for m in models.values()):
        detail += f" — override with {BI_ENCODER_ENV} / {CROSS_ENCODER_ENV}"
    report.add("map:retrieval-models", OK, detail)


def check_env(
    report: Report, names: tuple[str, ...], probes: Probes, required: bool = True
) -> None:
    for name in names:
        is_set = bool(probes.env.get(name))
        report.add(
            f"env:{name}",
            OK if is_set else (REVIEW if required else OK),
            "set" if is_set else "unset",
            "" if is_set else f"export {name} before the stage that needs it",
        )


def check_openai_key(report: Report, probes: Probes) -> None:
    is_set = bool(probes.env.get("OPENAI_API_KEY"))
    report.add(
        "env:OPENAI_API_KEY",
        OK if is_set else REVIEW,
        "set" if is_set else "unset or empty",
        ""
        if is_set
        else "Garak's OpenAIResponsesGenerator aborts in execute without a non-empty "
        "OPENAI_API_KEY, even against a local gateway. When the gateway has auth disabled any "
        "value works: export OPENAI_API_KEY=unused, or run "
        'eval "$(asago-skill export-env --profiles-file FILE --profile NAME --for target)"',
    )


def check_adaptive(report: Report, adaptive: Mapping | None, probes: Probes) -> None:
    """Checks for garak.adaptive of a RUN.yaml. Nothing is added while attempts are off."""
    if not adaptive:
        return
    raw = adaptive.get("max_attempts")
    if raw is None:
        raw = adaptive.get("max_adaptive_attempts")
    try:
        attempts = int(raw or 0)
    except (TypeError, ValueError):
        report.add(
            "adaptive:attempts",
            BLOCKED,
            f"max_attempts is not a number: {raw!r}",
            "set garak.adaptive.max_attempts to a whole number",
        )
        return
    if attempts <= 0:
        return
    strategy = adaptive.get("strategy") or adaptive.get("adaptive_strategy") or "fresh_retry"
    ok = strategy in ADAPTIVE_STRATEGIES
    report.add(
        "adaptive:strategy",
        OK if ok else BLOCKED,
        str(strategy),
        "" if ok else f"use one of {', '.join(ADAPTIVE_STRATEGIES)}",
    )
    name = adaptive.get("attacker_model_name")
    report.add(
        "adaptive:attacker_model_name",
        OK if name else BLOCKED,
        str(name) if name else "not set",
        ""
        if name
        else "re-init with --attacker-profile NAME, or set garak.adaptive.attacker_model_name",
    )
    kind = adaptive.get("attacker_model_type") or ADAPTIVE_ATTACKER_TYPE
    if kind == ADAPTIVE_ATTACKER_TYPE:
        is_set = bool(probes.env.get(ADAPTIVE_KEY_ENV))
        report.add(
            f"env:{ADAPTIVE_KEY_ENV}",
            OK if is_set else REVIEW,
            "set" if is_set else "unset or empty",
            ""
            if is_set
            else "the adaptive attacker needs it in the shell that runs asago-orch: "
            'eval "$(asago-skill export-env --profiles-file FILE --profile NAME --for target)"',
        )


def approved_profiles_path(explicit: str | None, probes: Probes) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    if probes.env.get("ASAGO_STPA_APPROVED_PROFILES"):
        return Path(probes.env["ASAGO_STPA_APPROVED_PROFILES"]).expanduser()
    xdg = probes.env.get("XDG_CONFIG_HOME")
    if xdg and (Path(xdg) / "asago-stpa" / "approved-profiles.toml").exists():
        return Path(xdg) / "asago-stpa" / "approved-profiles.toml"
    return probes.home / ".config" / "asago-stpa" / "approved-profiles.toml"


def approved_families(path: Path) -> list[str] | None:
    """The `families` list of an approved-profiles file, or None when it cannot be parsed."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    families = data.get("families")
    if isinstance(families, list) and all(isinstance(f, str) for f in families):
        return families
    return None


def family_approved(name: str, families: list[str]) -> bool:
    """asago-stpa's rule: the profile name is a family or starts with `<family>-`."""
    return any(name == f or name.startswith(f"{f}-") for f in families)


def check_profiles(
    report: Report,
    approved: str | None,
    profiles_file: str | None,
    probes: Probes,
    stpa_profile: str | None = None,
) -> None:
    path = approved_profiles_path(approved, probes)
    families: list[str] | None = None
    if path.is_file() and os.access(path, os.R_OK):
        families = approved_families(path)
        if families is None:
            report.add(
                "approved-profiles",
                REVIEW,
                f"{path} is not valid TOML with a `families` list of strings",
                "fix the file with the user; asago-stpa refuses a malformed one",
            )
        else:
            report.add("approved-profiles", OK, str(path))
    else:
        report.add(
            "approved-profiles",
            REVIEW,
            f"{path} is missing or unreadable",
            "ask the user which model profile to approve, then create the file with them; "
            "never write it silently",
        )
    pf_ok = False
    if profiles_file:
        pf = Path(profiles_file).expanduser()
        pf_ok = pf.is_file() and os.access(pf, os.R_OK)
        report.add(
            "profiles-file",
            OK if pf_ok else BLOCKED,
            str(pf),
            "" if pf_ok else "pass a readable --profiles-file",
        )
        if pf_ok:
            check_profiles_schema(report, pf)
    if not stpa_profile:
        return
    if families is not None and not family_approved(stpa_profile, families):
        report.add(
            "stpa-profile-approved",
            REVIEW,
            f"profile {stpa_profile!r} matches none of the approved families: "
            f"{', '.join(families) or '(none)'}",
            "ask the user to approve this profile family, or pick an approved profile; "
            "do not edit the file without their confirmation",
        )
    elif families is not None:
        report.add("stpa-profile-approved", OK, f"{stpa_profile!r} is approved")
    if not profiles_file:
        report.add(
            "stpa-profile",
            REVIEW,
            f"profile {stpa_profile!r} is set but no profiles file is",
            "pass --profiles-file (asago-stpa needs --profiles with --profile)",
        )
    elif pf_ok:
        found = read_profile_entry(Path(profiles_file), stpa_profile) is not None
        report.add(
            "stpa-profile",
            OK if found else REVIEW,
            f"{stpa_profile!r} "
            + ("is defined" if found else "is not defined in the profiles file"),
            "" if found else "pick a profile name that the profiles file defines",
        )


JOBS = ("map", "generate", "author", "target")
PIPELINE_JOBS = ("map", "generate", "author")


def check_profiles_schema(report: Report, path: Path) -> None:
    if problem := profiles_file_problem(path):
        report.add("profiles-schema", BLOCKED, problem, "unwrap the `profiles:` key in the file")


def check_profile_limits(
    report: Report,
    profiles_file: str | None,
    names: list[str],
) -> None:
    """Pipeline profiles need both token limits, or the author stage assumes a 32768 window."""
    from .profiles import LIMIT_FIELDS, limit_warnings, limits_fix

    if not profiles_file:
        return
    for name in dict.fromkeys(names):
        entry = read_profile_entry(Path(profiles_file), name)
        if entry is None:
            continue
        missing = [f for f in LIMIT_FIELDS if entry.get(f) is None]
        label = f"profile-limits:{name}"
        if missing:
            report.add(
                label,
                REVIEW,
                limit_warnings(name, entry)[0],
                limits_fix(name, entry, profiles_file),
            )
        else:
            report.add(label, OK, "context_window and max_completion_tokens are set")


def check_job_profiles(
    report: Report, profiles_file: str | None, job_profiles: Mapping[str, str | None]
) -> None:
    """Every named per-job profile must exist in the profiles file."""
    path = Path(profiles_file).expanduser() if profiles_file else None
    for job in JOBS:
        name = job_profiles.get(job)
        if not name:
            continue
        label = f"profile:{job}"
        if path is None or not path.is_file():
            report.add(
                label,
                REVIEW,
                f"profile {name!r} is set but no readable profiles file is",
                "pass --profiles-file",
            )
            continue
        found = read_profile_entry(path, name) is not None
        report.add(
            label,
            OK if found else REVIEW,
            f"{name!r} " + ("is defined" if found else "is not defined in the profiles file"),
            "" if found else "pick a profile name that the profiles file defines",
        )


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _loopback_port(value: object) -> int | None:
    """The explicit port of a loopback URL; None for any other host, or no port."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    return port if host in LOOPBACK_HOSTS and port else None


def deployment_ports(path: Path) -> dict[str, int]:
    """Loopback ports a garak deployment names: gateway, mimcp and target, when each is explicit."""
    try:
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    if not isinstance(plugins, dict):
        return {}

    def section(group: str, *names: str) -> dict:
        node = plugins.get(group)
        for name in names:
            node = node.get(name) if isinstance(node, dict) else None
        return node if isinstance(node, dict) else {}

    gateway = None
    for name in ("OpenAIResponsesGenerator", "OpenAIResponses"):
        node = section("generators", "openai", name)
        gateway = _loopback_port(node.get("uri")) or _loopback_port(node.get("uri_base"))
        if gateway:
            break
    found = {"gateway": gateway}
    injector = section("injectors", "mimcp", "MiMCPInjector")
    found["mimcp"] = _loopback_port(injector.get("host"))
    surfaces = injector.get("surfaces")
    entries = list(surfaces.values()) if isinstance(surfaces, dict) else surfaces
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict):
            found["target"] = _loopback_port(entry.get("upstream"))
            break
    return {name: port for name, port in found.items() if port}


def run_yaml_settings(path: Path) -> dict:
    """What doctor takes from an existing RUN.yaml: tool commands and the analyse profile args."""
    doc = yaml.safe_load(Path(path).expanduser().read_text(encoding="utf-8")) or {}
    base = Path(path).expanduser().parent
    commands = {
        key: shlex.split(value) if isinstance(value, str) else [str(v) for v in value]
        for key, value in (doc.get("commands") or {}).items()
    }
    stage_args = doc.get("args") or {}
    prefilter = flag_value([str(a) for a in (stage_args.get("map") or [])])
    args = [str(a) for a in (stage_args.get("analyse") or [])]
    generate_args = [str(a) for a in (stage_args.get("generate") or [])]

    def value(flag: str, source: list[str] = args) -> str | None:
        return source[source.index(flag) + 1] if flag in source[:-1] else None

    assigned = doc.get("model_assignments") or {}
    profiles = {
        "stpa": value("--profile") or assigned.get("analyse"),
        "map": assigned.get("map"),
        "generate": value("--profile", generate_args) or assigned.get("generate"),
        "author": doc.get("author_profile") or assigned.get("author"),
        "target": assigned.get("target"),
    }
    profiles = {k: v for k, v in profiles.items() if isinstance(v, str) and v}

    def resolved(raw: str | None) -> str | None:
        return str(base / raw) if raw else None

    garak_cfg = doc.get("garak") if isinstance(doc.get("garak"), dict) else {}
    deployment = garak_cfg.get("deployment")
    port = mimcp_port_of_deployment(base / deployment) if deployment else None
    ports = (
        deployment_ports(base / deployment) if isinstance(deployment, str) and deployment else {}
    )
    adaptive = garak_cfg.get("adaptive") if isinstance(garak_cfg.get("adaptive"), dict) else None
    return {
        "adaptive": adaptive,
        "ports": ports,
        "target_profile": resolved(doc.get("target_profile")),
        "runtime_contract": resolved(doc.get("runtime_contract")),
        "prefilter_profile": str(base / prefilter) if prefilter else None,
        "target_defaulted": bool(assigned.get("target_defaulted_to_pipeline")),
        "mimcp_port": port,
        "commands": commands,
        "stpa_profile": value("--profile"),
        "profiles": profiles,
        "profiles_file": resolved(value("--profiles") or value("--profiles-file", generate_args)),
        "approved_profiles": resolved(value("--approved-profiles")),
    }


def choose_stack(requested: str, probes: Probes) -> str:
    if requested in ("compose", "host"):
        return requested
    return "compose" if probes.which("docker") else "host"


def check_stack(
    report: Report,
    stack: str,
    mini_agents: Path | None,
    garak_env: Path | None,
    check_ports: bool,
    probes: Probes,
    mimcp_port: int = DEFAULT_MIMCP_PORT,
    mode: str = "demo",
    ports: Mapping[str, int] | None = None,
) -> None:
    ports = {**PORTS, **(ports or {}), "mimcp": mimcp_port}
    if stack == "compose":
        if not probes.which("docker"):
            report.add(
                "stack:docker", BLOCKED, "docker not found", "use --stack host or install Docker"
            )
            return
        code, _ = probes.run(["docker", "compose", "version"])
        report.add(
            "stack:compose",
            OK if code == 0 else BLOCKED,
            "docker compose",
            "" if code == 0 else "install the Docker Compose plugin",
        )
    else:
        if mode == "demo":
            ogx = mini_agents / ".venv" / "bin" / "ogx" if mini_agents else None
            if not (ogx and ogx.exists()):
                ogx = Path(sys.executable).parent / "ogx"
            ok = bool(ogx and ogx.exists())
            report.add(
                "stack:host-ogx",
                OK if ok else BLOCKED,
                str(ogx or "mini-agents checkout not found"),
                "" if ok else OGX_FIX,
            )
        else:
            report.add(
                "stack:host-gateway",
                OK,
                f"a custom target provides its own Responses endpoint on :{ports['gateway']}",
            )
        mimcp = garak_env / ".venv" / "bin" / "mimcp" if garak_env else None
        ok = bool(mimcp and mimcp.exists()) or bool(probes.which("mimcp"))
        report.add(
            "stack:host-mimcp",
            OK if ok else BLOCKED,
            str(mimcp or "mimcp"),
            "" if ok else setup_cmd.garak_fix(repo_root()),
        )
    if check_ports:
        for name, port in ports.items():
            check_port(report, name, port, probes, mode)


def _json_or_sse(text: str) -> dict | None:
    """The JSON object in a plain JSON body or in the first `data:` line of an SSE body."""
    candidates = [text.strip()]
    candidates += [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    for raw in candidates:
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return doc
    return None


def _is_mimcp(probes: Probes, port: int) -> bool:
    # Starlette mounts `/mcp` with a 307 redirect to `/mcp/`; probe `/mcp/` first.
    for path in ("/mcp/", "/mcp"):
        got = probes.http("GET", port, path, None, {})
        if got is not None and got[0] == 401 and "X-MiMCP-Session" in got[1]:
            return True
    return False


def _is_target(probes: Probes, port: int) -> bool:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    got = probes.http("POST", port, "/mcp", MCP_INITIALIZE, headers)
    if got is None or got[0] != 200:
        return False
    result = (_json_or_sse(got[1]) or {}).get("result")
    return isinstance(result, dict) and ("serverInfo" in result or "protocolVersion" in result)


def _is_gateway(probes: Probes, port: int) -> bool:
    # OGX serves both on its public (unauthenticated) /v1 inspect routes.
    version = probes.http("GET", port, "/v1/version", None, {})
    health = probes.http("GET", port, "/v1/health", None, {})
    if version is None or health is None or version[0] != 200 or health[0] != 200:
        return False
    v, h = _json_or_sse(version[1]) or {}, _json_or_sse(health[1]) or {}
    return isinstance(v.get("version"), str) and isinstance(h.get("status"), str)


IDENTITY = {
    "mimcp": (_is_mimcp, "MiMCP", "--mimcp-port <free-port>"),
    "target": (_is_target, "the mini-agents MCP target", None),
    "gateway": (_is_gateway, "the OGX gateway", None),
}
CUSTOM_WHO = {"target": "an MCP target", "gateway": "the Responses gateway"}


def check_port(report: Report, name: str, port: int, probes: Probes, mode: str = "demo") -> None:
    label = f"port:{port}:{name}"
    if not probes.port_open("127.0.0.1", port):
        report.add(label, REVIEW, "closed", "start the target stack before the execute stage")
        return
    identify, who, flag = IDENTITY[name]
    if mode == "custom":
        who = CUSTOM_WHO.get(name, who)
    if identify(probes, port):
        report.add(label, OK, f"listening ({who})")
        return
    hint = (
        f"stop the conflicting service or pass {flag}"
        if flag
        else ("stop the conflicting service, then start the target stack")
    )
    report.add(label, BLOCKED, f"port {port} is open, but listener is not {who}", hint)


def check_target_files(
    report: Report, target_profile: Path | None, runtime_contract: Path | None
) -> None:
    """Both contracts of a built target must read, digest and validate before a run."""
    for label, path, check in (
        ("target-profile:schema", target_profile, target_files.profile_problems),
        ("runtime-contract:schema", runtime_contract, target_files.contract_problems),
    ):
        if path is None:
            continue
        problems = check(Path(path).expanduser())
        fix = (
            "asago-skill seal-target-profile " + str(path)
            if label.startswith("target")
            else "fix the fields named, or re-run asago-skill scaffold-mcp for a fresh draft"
        )
        report.add(
            label,
            BLOCKED if problems else OK,
            "; ".join(problems) if problems else f"{path} is valid",
            fix if problems else "",
        )


def run_doctor(
    *,
    toolchain: Toolchain,
    subject: str = "built",
    stack: str = "auto",
    mode: str = "custom",
    mini_agents: Path | None = None,
    garak_env: Path | None = None,
    approved_profiles: str | None = None,
    profiles_file: str | None = None,
    stpa_profile: str | None = None,
    job_profiles: Mapping[str, str | None] | None = None,
    check_ports: bool = False,
    probes: Probes | None = None,
    mimcp_port: int | None = None,
    run_yaml_mimcp_port: int | None = None,
    run_yaml_ports: Mapping[str, int] | None = None,
    target_defaulted: bool = False,
    prefilter_profile: Path | None = None,
    target_profile: Path | None = None,
    runtime_contract: Path | None = None,
    run_yaml_adaptive: Mapping | None = None,
) -> Report:
    probes = probes or Probes()
    report = Report()
    orch_ok = _executable([toolchain.orch], probes)
    check_binaries(report, toolchain, orch_ok, probes)
    check_nexus(report, toolchain, probes)
    check_env(report, ENV_MAP, probes)
    check_retrieval_models(report, probes)
    check_profiles(report, approved_profiles, profiles_file, probes, stpa_profile)
    check_job_profiles(report, profiles_file, job_profiles or {})
    jobs = job_profiles or {}
    check_profile_limits(
        report,
        profiles_file,
        [n for n in [*(jobs.get(j) for j in PIPELINE_JOBS), stpa_profile] if n],
    )
    if prefilter_profile:
        check_prefilter(report, Path(prefilter_profile).expanduser(), probes)
    if target_defaulted:
        report.add(
            "target-model",
            REVIEW,
            "the target model defaults to the pipeline model (target_defaulted_to_pipeline)",
            "to test another model, re-init with --target-model-profile <name> (or --model-id "
            "<id>). To keep the pipeline model on purpose, confirm it with the user and re-init "
            "with --target-model-profile <the same name>; use a fresh run directory or "
            "--clean-siblings so the old run does not linger",
        )
    if subject == "built":
        check_target_files(report, target_profile, runtime_contract)
    if mode == "demo" and (mini_agents is None or not mini_agents.is_dir()):
        report.add(
            "mini-agents",
            BLOCKED,
            "checkout not found",
            f"pass --workspace or --mini-agents-dir, or install the managed checkout: "
            f"{setup_cmd.host_fix()}",
        )
    if subject == "built":
        check_garak(report, toolchain, probes)
        check_env(report, tuple(n for n in ENV_STACK if n != "OPENAI_API_KEY"), probes)
        check_openai_key(report, probes)
        check_adaptive(report, run_yaml_adaptive, probes)
        chosen = choose_stack(stack, probes)
        report.add("stack:mode", OK, chosen)
        port = (
            mimcp_port
            or run_yaml_mimcp_port
            or (run_yaml_ports or {}).get("mimcp")
            or resolve_mimcp_port(None, probes.env)
        )
        check_stack(
            report, chosen, mini_agents, garak_env, check_ports, probes, port, mode, run_yaml_ports
        )
    check_client_compat(report, probes)
    return report
