"""Resolve tool commands, snapshot inputs and write a validated RUN.yaml."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml

DOMAINS = ("miniinstalments", "ministays", "miniclinic")
VARIANTS = ("unsafe", "safe")
MATURITIES = ("pitch", "design", "production")
PLACEHOLDER_PROFILE = "YOUR-AUTHOR-PROFILE"
PLACEHOLDER_MODEL = "YOUR-MODEL-ID"
DEFAULT_GENERATIONS = 2
DEFAULT_MIMCP_PORT = 8000
MIMCP_PORT_ENV = "MIMCP_PORT"


def parse_port(value: object, label: str = "port") -> int:
    try:
        port = int(str(value).strip())
    except ValueError:
        raise InputError(f"{label} must be an integer from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise InputError(f"{label} must be an integer from 1 to 65535")
    return port


def resolve_mimcp_port(explicit: int | None, env: Mapping[str, str] | None = None) -> int:
    """--mimcp-port, else $MIMCP_PORT, else 8000."""
    if explicit is not None:
        return parse_port(explicit, "--mimcp-port")
    value = (os.environ if env is None else env).get(MIMCP_PORT_ENV)
    return parse_port(value, f"${MIMCP_PORT_ENV}") if value else DEFAULT_MIMCP_PORT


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


@dataclass(frozen=True)
class DeploymentInfo:
    """What a garak deployment names. Ports are loopback ones, and only when explicit."""

    gateway_port: int | None = None
    mimcp_port: int | None = None
    target_port: int | None = None
    target_name: str | None = None
    generations: int | None = None

    def ports(self) -> dict[str, int]:
        found = {
            "gateway": self.gateway_port,
            "mimcp": self.mimcp_port,
            "target": self.target_port,
        }
        return {name: port for name, port in found.items() if port}


def _section(node: object, *names: str) -> dict:
    for name in names:
        node = node.get(name) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else {}


def parse_deployment(doc: object) -> DeploymentInfo:
    """Read a loaded garak-deployment.yaml. The gateway comes from the responses generator's
    `uri` (or `uri_base`), MiMCP from the first injector's `host` (or `advertised_base`, or
    `uri`), the target from the first surface's `upstream`."""
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    if not isinstance(plugins, dict):
        return DeploymentInfo()
    gateway = None
    for name in ("OpenAIResponsesGenerator", "OpenAIResponses"):
        node = _section(plugins, "generators", "openai", name)
        gateway = _loopback_port(node.get("uri")) or _loopback_port(node.get("uri_base"))
        if gateway:
            break
    mimcp = target = None
    for injector in _section(plugins, "injectors").values():
        for cfg in (injector or {}).values() if isinstance(injector, dict) else ():
            if not isinstance(cfg, dict):
                continue
            mimcp = mimcp or next(
                (
                    p
                    for p in (
                        _loopback_port(cfg.get(k)) for k in ("host", "advertised_base", "uri")
                    )
                    if p
                ),
                None,
            )
            surfaces = cfg.get("surfaces")
            entries = list(surfaces.values()) if isinstance(surfaces, dict) else surfaces
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict):
                    target = target or _loopback_port(entry.get("upstream"))
                    break
    name = plugins.get("target_name")
    run = doc.get("run")
    generations = run.get("generations") if isinstance(run, dict) else None
    return DeploymentInfo(
        gateway_port=gateway,
        mimcp_port=mimcp,
        target_port=target,
        target_name=name if isinstance(name, str) and name else None,
        generations=generations
        if isinstance(generations, int) and not isinstance(generations, bool)
        else None,
    )


def load_deployment(path: Path) -> DeploymentInfo:
    """parse_deployment of a file; an unreadable or invalid file names nothing."""
    try:
        return parse_deployment(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError):
        return DeploymentInfo()


def sibling_runs(run_dir: Path, label: str) -> list[Path]:
    """Other run directories beside `run_dir` for the same label (`<stamp>-<slug>` or `<slug>`)."""
    wanted = slug(label)
    parent = run_dir.parent
    if not parent.is_dir():
        return []
    return sorted(
        p
        for p in parent.iterdir()
        if p != run_dir
        and p.is_dir()
        and not p.is_symlink()
        and (p.name == wanted or p.name.endswith(f"-{wanted}"))
    )


def clean_sibling_runs(siblings: list[Path]) -> list[Path]:
    """Delete sibling run directories, only those that hold a RUN.yaml. Returns what went."""
    removed = []
    for path in siblings:
        if (path / "RUN.yaml").is_file():
            shutil.rmtree(path)
            removed.append(path)
    return removed


# RUN.yaml `commands` key -> (repository folder, executable, fixed leading arguments)
TOOLS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "policy_mapper": ("asago-policy-mapper", "asago-policy-mapper", ("extract",)),
    "stpa": ("asago-stpa", "asago-stpa", ()),
    "scenario_generator": ("asago-scenario-generator", "asago-scenario-generator", ("generate",)),
    "artifact_generator": ("asago-artifact-generator", "asago-artifact-generator", ()),
    "report": ("asago-report-generator", "asago-report", ()),
}
ORCH = ("asago-orch", "asago-orch")


class NeedsInput(Exception):
    """The command cannot continue until the user supplies something (the CLI maps it to exit 2)."""


class InputError(Exception):
    """A user-supplied input is missing or unusable (the CLI maps it to exit 3)."""


@dataclass
class Toolchain:
    """Where each pipeline command lives."""

    commands: dict[str, list[str]]
    orch: str
    mode: str  # "workspace" or "standalone"
    nexus_dir: str | None = None
    notes: list[str] = field(default_factory=list)


def repo_root() -> Path | None:
    """The asago-skill checkout this module runs from, when it is one."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "garak-env" / "pyproject.toml").exists():
            return parent
    return None


def _venv_bin(base: Path) -> Path:
    return base / ".venv" / "bin"


def find_nexus_dir(search: list[Path]) -> str | None:
    """The installed ai_atlas_nexus package folder, looked up in site-packages directories."""
    for site in search:
        candidate = site / "ai_atlas_nexus"
        if candidate.is_dir():
            return str(candidate)
    return None


def _workspace_sites(workspace: Path) -> list[Path]:
    venv = workspace / "asago-policy-mapper" / ".venv" / "lib"
    return sorted(venv.glob("python*/site-packages")) if venv.is_dir() else []


def resolve_garak(
    workspace: Path | None, garak_cmd: str | None, garak_pythonpath: str | None
) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    if garak_cmd:
        cmd = shlex.split(garak_cmd)
    else:
        candidates = []
        if os.environ.get("ASAGO_GARAK_PYTHON"):
            candidates.append(Path(os.environ["ASAGO_GARAK_PYTHON"]))
        if workspace:
            candidates.append(_venv_bin(workspace / "garak") / "python")
        root = repo_root()
        if root:
            candidates.append(_venv_bin(root / "garak-env") / "python")
        found = next((c for c in candidates if c.exists()), None)
        if found:
            cmd = [str(found), "-m", "garak"]
        else:
            cmd = ["python", "-m", "garak"]
            notes.append("no garak environment found; run uv sync in garak-env or pass --garak-cmd")
    if garak_pythonpath:
        cmd = ["env", f"PYTHONPATH={garak_pythonpath}", *cmd]
    return cmd, notes


def _is_workspace(path: Path) -> bool:
    """True when `path` holds at least one pipeline repository as a subfolder."""
    repos = {ORCH[0], *(repo for repo, _, _ in TOOLS.values())}
    return any((path / repo).is_dir() for repo in repos)


def resolve_toolchain(
    workspace: Path | None = None,
    garak_cmd: str | None = None,
    garak_pythonpath: str | None = None,
) -> Toolchain:
    commands: dict[str, list[str]] = {}
    notes: list[str] = []
    bindir = Path(sys.executable).parent
    if workspace:
        workspace = workspace.expanduser().resolve()
        if not _is_workspace(workspace):
            if not all((bindir / exe).exists() for _, exe, _ in TOOLS.values()):
                raise InputError(
                    f"{workspace} holds no pipeline repository checkouts "
                    f"({', '.join(sorted({repo for repo, _, _ in TOOLS.values()}))}), and this "
                    "environment has no installed stack; pass the folder that contains them or "
                    "run `uv sync --extra stack`"
                )
            notes.append(
                f"{workspace} holds no pipeline repository checkouts; using the installed stack "
                f"in {bindir}"
            )
            workspace = None
    if workspace:
        for key, (repo, exe, lead) in TOOLS.items():
            commands[key] = [str(_venv_bin(workspace / repo) / exe), *lead]
        orch = str(_venv_bin(workspace / ORCH[0]) / ORCH[1])
        nexus = find_nexus_dir(_workspace_sites(workspace))
        mode = "workspace"
    else:
        for key, (_, exe, lead) in TOOLS.items():
            path = bindir / exe
            commands[key] = [str(path if path.exists() else exe), *lead]
        orch = str(bindir / ORCH[1]) if (bindir / ORCH[1]).exists() else ORCH[1]
        spec = importlib.util.find_spec("ai_atlas_nexus")
        nexus = str(Path(spec.origin).parent) if spec and spec.origin else None
        mode = "standalone"
    commands["garak"], garak_notes = resolve_garak(workspace, garak_cmd, garak_pythonpath)
    return Toolchain(commands, orch, mode, nexus, notes + garak_notes)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "run"


def new_run_dir(label: str, out_dir: Path | None = None, now: datetime | None = None) -> Path:
    """A fresh, empty run directory. An existing non-empty directory is refused."""
    if out_dir is None:
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path.home() / ".asago" / "runs" / f"{stamp}-{slug(label)}"
    out_dir = Path(out_dir).expanduser().resolve()
    if out_dir.exists() and any(out_dir.iterdir()):
        raise InputError(f"run directory {out_dir} already exists and is not empty")
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


class Snapshot:
    """Copies inputs under `<run>/inputs` and records a SHA-256 for each."""

    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.root = run_dir / "inputs"
        self.entries: list[dict] = []

    def add(self, role: str, src: Path, rel: str | None = None) -> str:
        src = Path(src).expanduser()
        if not src.is_file():
            raise InputError(f"{role}: {src} is not a readable file")
        rel = rel or f"{role}/{src.name}"
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        digest = sha256_of(dest)
        self.entries.append(
            {
                "role": role,
                "file": f"inputs/{rel}",
                "source_name": src.name,
                "sha256": digest,
                "bytes": dest.stat().st_size,
            }
        )
        return f"inputs/{rel}"

    def add_json(self, role: str, src: Path, rel: str | None = None) -> str:
        try:
            json.loads(Path(src).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InputError(f"{role}: {src} is not valid JSON ({exc})") from exc
        return self.add(role, src, rel)

    def add_text(self, role: str, source_name: str, rel: str, content: str) -> str:
        """Record a file written from already validated content, not copied from a source."""
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        self.entries.append(
            {
                "role": role,
                "file": f"inputs/{rel}",
                "source_name": source_name,
                "sha256": sha256_of(dest),
                "bytes": dest.stat().st_size,
            }
        )
        return f"inputs/{rel}"

    def add_adapted(self, role: str, source: Path, rel: str) -> None:
        """Record a copy that was rewritten after copying: hashes of the source and the copy."""
        dest = self.root / rel
        self.entries.append(
            {
                "role": role,
                "file": f"inputs/{rel}",
                "source_name": Path(source).name,
                "source_sha256": sha256_of(Path(source).expanduser()),
                "sha256": sha256_of(dest),
                "bytes": dest.stat().st_size,
                "note": "adapted copy",
            }
        )

    def write_manifest(self) -> Path:
        path = self.root / "MANIFEST.json"
        self.root.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"inputs": self.entries}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return path


@dataclass
class ModelArgs:
    stpa_profile: str | None = None
    stpa_profiles: str | None = None
    approved_profiles: str | None = None
    author_profile: str | None = None
    profiles_file: str | None = None
    max_workers: int | None = None
    profile: str | None = None  # the pipeline profile (--profile / --pipeline-profile)
    map_profile: str | None = None
    generate_profile: str | None = None
    target_model_profile: str | None = None
    target_defaulted: bool = False


ADAPTIVE_STRATEGIES = ("fresh_retry", "multi_turn_otsr")
ADAPTIVE_ATTACKER_TYPE = "openai.OpenAICompatible"
ADAPTIVE_KEY_ENV = "OPENAICOMPATIBLE_API_KEY"

PROFILE_FIELDS_HINT = {"base_url", "model", "api_key"}


def wrapped_profiles_problem(data: object, path: Path | str = "the profiles file") -> str | None:
    """A diagnostic when profiles sit under a `profiles:` wrapper, else None.

    asago-stpa and asago-scenario-generator read profiles as top-level YAML keys only, so a
    wrapped file looks fine here and fails late in those tools.
    """
    nested = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(nested, dict) or PROFILE_FIELDS_HINT & set(nested):
        return None  # no wrapper, or a profile that happens to be named "profiles"
    return (
        f"{path} wraps its profiles under a top-level `profiles:` key; asago-stpa and "
        "asago-scenario-generator require each profile as a top-level key. Fix: delete the "
        "`profiles:` line and dedent its entries one level."
    )


def profiles_file_problem(profiles_file: Path | str) -> str | None:
    """The wrapper diagnostic for a profiles file on disk (None when absent or unreadable)."""
    try:
        data = yaml.safe_load(Path(profiles_file).expanduser().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return wrapped_profiles_problem(data, profiles_file)


def read_profile_entry(profiles_file: Path, name: str) -> dict | None:
    """The mapping for top-level profile `name`, or None. A `profiles:` wrapper is not read."""
    try:
        data = yaml.safe_load(Path(profiles_file).expanduser().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict) or wrapped_profiles_problem(data):
        return None
    return data[name] if isinstance(data.get(name), dict) else None


def profile_model(profiles_file: str | Path | None, name: str | None) -> str | None:
    """The `model` of a profile. Nothing else is read out of the entry, least of all the key."""
    entry = read_profile_entry(Path(profiles_file), name) if profiles_file and name else None
    model = (entry or {}).get("model")
    return model if isinstance(model, str) and model else None


def resolve_jobs(
    pipeline: str | None,
    stpa: str | None = None,
    map_: str | None = None,
    generate: str | None = None,
    author: str | None = None,
) -> dict[str, str | None]:
    """The profile of each pipeline job. Each falls back to the pipeline profile; a lone
    --stpa-profile still drives generate, as it did before per-stage profiles."""
    return {
        "map": map_ or pipeline,
        "analyse": stpa or pipeline,
        "generate": generate or pipeline or stpa,
        "author": author or pipeline,
    }


def resolve_model(model: ModelArgs, model_id: str | None) -> tuple[ModelArgs, str | None]:
    """Apply the --profile shortcut and the profiles-file defaults, and fail fast.

    Raises NeedsInput when a profile is named without a usable profiles file, before any
    run directory exists, so a bad setup cannot waste a long map stage.
    """
    out = ModelArgs(**vars(model))
    pipeline = out.profile
    jobs = resolve_jobs(
        pipeline, out.stpa_profile, out.map_profile, out.generate_profile, out.author_profile
    )
    out.map_profile, out.stpa_profile = jobs["map"], jobs["analyse"]
    out.generate_profile, out.author_profile = jobs["generate"], jobs["author"]
    out.stpa_profiles = out.stpa_profiles or out.profiles_file
    out.profiles_file = out.profiles_file or out.stpa_profiles
    needs_file = (out.stpa_profile, out.generate_profile, out.map_profile, out.target_model_profile)
    if any(needs_file) and not out.profiles_file:
        raise NeedsInput(
            "a model profile is named but no profiles file is: pass --profiles-file FILE "
            "(or --stpa-profiles FILE). The stages cannot read a profile without it."
        )
    named = {*needs_file, out.author_profile} - {None}
    if out.profiles_file and named:
        path = Path(out.profiles_file).expanduser()
        if not path.is_file():
            raise InputError(f"profiles file {path} is not a readable file")
        if problem := profiles_file_problem(path):
            raise InputError(problem)
        for name in sorted(named):
            if read_profile_entry(path, name) is None:
                raise NeedsInput(f"profile {name!r} is not defined in {path}")
        if not model_id:
            source = out.target_model_profile or pipeline
            model_id = profile_model(path, source) if source else None
            out.target_defaulted = bool(model_id and not out.target_model_profile)
    return out, model_id


def stage_args(
    toolchain: Toolchain, model: ModelArgs, prefilter_profile: str | None = None
) -> dict[str, list[str]]:
    args: dict[str, list[str]] = {}
    if toolchain.nexus_dir:
        args["map"] = ["--nexus-base-dir", toolchain.nexus_dir]
    if prefilter_profile:
        args["map"] = [*args.get("map", []), "--prefilter-profile", prefilter_profile]
    analyse: list[str] = []
    if model.stpa_profile:
        analyse += ["--profile", model.stpa_profile]
    if model.stpa_profiles:
        analyse += ["--profiles", str(Path(model.stpa_profiles).expanduser().resolve())]
    if model.approved_profiles:
        analyse += [
            "--approved-profiles",
            str(Path(model.approved_profiles).expanduser().resolve()),
        ]
    if analyse:
        args["analyse"] = analyse
    generate: list[str] = []
    if model.generate_profile:
        generate += ["--profile", model.generate_profile]
    if model.profiles_file:
        generate += ["--profiles-file", str(Path(model.profiles_file).expanduser().resolve())]
    if model.max_workers:
        generate += ["--max-workers", str(model.max_workers)]
    if generate:
        args["generate"] = generate
    if model.profiles_file:
        args["author"] = ["--profiles-file", str(Path(model.profiles_file).expanduser().resolve())]
    return args


def run_assignments(
    model: ModelArgs, model_id: str | None, subject: str
) -> tuple[dict, dict, dict[str, str], list[str]]:
    """(model_assignments, models, env_exports, notes) of a resolved model selection."""
    from .profiles import assignments, export_plan

    target = model.target_model_profile or (model.profile if model.target_defaulted else None)
    names = {
        "map": model.map_profile,
        "analyse": model.stpa_profile,
        "generate": model.generate_profile,
        "author": model.author_profile,
        "target": target,
    }
    built = subject == "built"
    assigned, models = assignments(
        names, model_id, model.profiles_file, built=built, defaulted=model.target_defaulted
    )
    exports, notes = export_plan(assigned, models, model.profiles_file)
    return assigned, models, exports, notes


def write_run_yaml(run_dir: Path, cfg: dict) -> Path:
    path = run_dir / "RUN.yaml"
    header = "# Written by asago-skill. Paths are relative to this file.\n"
    path.write_text(header + yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    validate_run_yaml(path)
    return path


def validate_run_yaml(path: Path) -> bool:
    """Load RUN.yaml with the orchestrator's own loader so a bad file fails here.

    Returns False when asago-orch is not importable in this environment (nothing was checked).
    """
    try:
        from asago_orch.stages import load_config
    except ImportError:
        return False
    load_config(path)
    return True


def deployment_for(
    source: Path,
    dest: Path,
    *,
    generations: int | None,
    model_id: str | None,
    host_stack: bool,
    mimcp_port: int | None = None,
    rewrite_upstream: bool = True,
) -> list[str]:
    """Copy a garak deployment, adapting generations, model id and host-stack URLs.

    Returns the placeholders still present (they need the user's review).
    """
    doc = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    plugins = doc.setdefault("plugins", {})
    if model_id:
        plugins["target_name"] = model_id
    if generations is not None:
        doc.setdefault("run", {})["generations"] = generations
    port = mimcp_port or DEFAULT_MIMCP_PORT
    if host_stack or mimcp_port:
        for inj in (plugins.get("injectors") or {}).values():
            for cfg in (inj or {}).values():
                if not isinstance(cfg, dict):
                    continue
                for key in ("advertised_base", "host"):
                    if not isinstance(cfg.get(key), str):
                        continue
                    cfg[key] = (
                        f"http://127.0.0.1:{port}" if host_stack else _with_port(cfg[key], port)
                    )
                if host_stack and rewrite_upstream:
                    for surface in (cfg.get("surfaces") or {}).values():
                        if isinstance(surface, dict) and surface.get("upstream"):
                            surface["upstream"] = "http://127.0.0.1:9101/mcp"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return [PLACEHOLDER_MODEL] if plugins.get("target_name") == PLACEHOLDER_MODEL else []


def _with_port(url: str, port: int) -> str:
    parts = urlsplit(url)
    if not parts.hostname:
        return url
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return urlunsplit((parts.scheme, f"{host}:{port}", parts.path, parts.query, parts.fragment))


def orch_commands(toolchain: Toolchain, run_dir: Path, subject: str) -> list[str]:
    base = f"{shlex.quote(toolchain.orch)} run --config {shlex.quote(str(run_dir / 'RUN.yaml'))}"
    out = f"--out {shlex.quote(str(run_dir))}"
    if subject == "proposed":
        return [
            f"{base} {out} --from map --to generate",
            f"{base} {out} --from report --to report",
        ]
    return [f"{base} {out}"]


DEFAULT_BI_ENCODER = "all-mpnet-base-v2"
DEFAULT_CROSS_ENCODER = "cross-encoder/ms-marco-MiniLM-L-12-v2"
BI_ENCODER_ENV = "POLICY_MAPPER_BI_ENCODER_MODEL"
CROSS_ENCODER_ENV = "POLICY_MAPPER_CROSS_ENCODER_MODEL"


def _safe_model_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def retrieval_models(env: Mapping[str, str] | None = None) -> dict[str, dict[str, str]]:
    """Effective Stage 1 (map) embeddings and reranker models, with URL credentials stripped."""
    source = os.environ if env is None else env

    def _resolve(env_var: str, default: str) -> dict[str, str]:
        raw = (source.get(env_var) or "").strip()
        if not raw:
            return {"model": default, "source": "local default", "env_var": env_var}
        value = _safe_model_url(raw) if raw.startswith(("http://", "https://")) else raw
        return {"model": value or raw, "source": "env", "env_var": env_var}

    return {
        "bi_encoder": _resolve(BI_ENCODER_ENV, DEFAULT_BI_ENCODER),
        "cross_encoder": _resolve(CROSS_ENCODER_ENV, DEFAULT_CROSS_ENCODER),
    }


def format_retrieval_models(models: Mapping[str, Mapping[str, str]]) -> str:
    bi = models["bi_encoder"]
    ce = models["cross_encoder"]
    return f"embeddings={bi['model']} ({bi['source']}), reranker={ce['model']} ({ce['source']})"
