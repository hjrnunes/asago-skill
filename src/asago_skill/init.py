"""init-demo and init-custom: build a run directory, snapshot inputs and write RUN.yaml."""

from __future__ import annotations

import json
import os
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

import yaml

from . import protected_data as protected_data_mod
from . import setup_cmd, target_files
from .prefilter import SNAPSHOT_REL, summary_note, validate_prefilter_profile
from .workspace import (
    ADAPTIVE_ATTACKER_TYPE,
    ADAPTIVE_STRATEGIES,
    BI_ENCODER_ENV,
    CROSS_ENCODER_ENV,
    DEFAULT_GENERATIONS,
    DEFAULT_MIMCP_PORT,
    DOMAINS,
    MATURITIES,
    PLACEHOLDER_MODEL,
    PLACEHOLDER_PROFILE,
    VARIANTS,
    InputError,
    ModelArgs,
    NeedsInput,
    Snapshot,
    Toolchain,
    clean_sibling_runs,
    deployment_for,
    format_retrieval_models,
    load_deployment,
    new_run_dir,
    orch_commands,
    read_profile_entry,
    repo_root,
    resolve_mimcp_port,
    resolve_model,
    retrieval_models,
    run_assignments,
    sibling_runs,
    stage_args,
    validate_run_yaml,
    write_run_yaml,
)


@dataclass
class Result:
    run_dir: Path
    run_yaml: Path
    commands: dict[str, list[str]]
    needs_review: list[str]
    manifest: Path
    notes: list[str]
    validated: bool
    model_assignments: dict | None = None
    models: dict | None = None
    env_exports: dict | None = None
    warnings: list[str] = field(default_factory=list)
    sibling_runs: list[str] = field(default_factory=list)
    removed_siblings: list[str] = field(default_factory=list)
    mimcp_port: int | None = None
    map_retrieval_models: dict | None = None
    prefilter: dict | None = None

    def to_dict(self) -> dict:
        extra = {"prefilter": self.prefilter} if self.prefilter else {}
        return {
            **extra,
            "warnings": self.warnings,
            "sibling_runs": self.sibling_runs,
            "removed_siblings": self.removed_siblings,
            "mimcp_port": self.mimcp_port,
            "model_assignments": self.model_assignments,
            "models": self.models,
            "map_retrieval_models": self.map_retrieval_models,
            "env_exports": self.env_exports,
            "run_dir": str(self.run_dir),
            "run_yaml": str(self.run_yaml),
            "inputs_manifest": str(self.manifest),
            "commands": self.commands,
            "needs_review": self.needs_review,
            "notes": self.notes,
            "run_yaml_validated": self.validated,
        }


LIVE_NOTES = (
    "map reads POLICY_MAPPER_BASE_URL, POLICY_MAPPER_MODEL and POLICY_MAPPER_API_KEY: export "
    "them from base_url, model and api_key of your profile in the profiles file. Never print them.",
    "Expect map to take about 10-15 min and analyse another 10-15 min. asago-orch prints only "
    "when a stage finishes, so silent output is normal; new files in the run directory show "
    "progress.",
)
HOST_NOTES = (
    "Host stack: run the three servers in the background (nohup, logs in the run directory) and "
    "stop them after the run. The gateway needs OPENAI_API_KEY, OPENAI_BASE_URL and MODEL_ID in "
    "its own environment. Confirm all three ports with asago-skill doctor --check-ports.",
)


def find_mini_agents(workspace: Path | None, explicit: Path | None) -> Path:
    candidates = [explicit, workspace / "mini-agents" if workspace else None]
    candidates.append(setup_cmd.managed_mini_agents(os.environ, Path.home()))
    for candidate in candidates:
        if candidate and (Path(candidate).expanduser() / "cases").is_dir():
            return Path(candidate).expanduser().resolve()
    raise InputError(
        "demo mode needs the mini-agents cases: pass --workspace DIR or --mini-agents-dir DIR "
        "(a checkout holding cases/<domain>/), or install mini-agents in this environment, or "
        f"run: asago-skill setup --tier host (clones {setup_cmd.MANAGED_MINI_AGENTS})"
    )


@dataclass
class DemoAssets:
    """Where the bundled demo cases and declarations are read from."""

    cases: Path
    declarations: Path
    checkout: Path | None  # a mini-agents source checkout; None for an installed wheel


def _installed_assets() -> tuple[Path, Path] | None:
    try:
        import mini_agents
    except ImportError:
        return None
    if hasattr(mini_agents, "cases_dir"):
        try:
            return mini_agents.cases_dir(), mini_agents.declarations_dir()
        except FileNotFoundError:
            return None
    root = resources.files("mini_agents")
    cases, decl = Path(str(root / "cases")), Path(str(root / "declarations"))
    return (cases, decl) if cases.is_dir() and decl.is_dir() else None


def resolve_demo_assets(workspace: Path | None, explicit: Path | None) -> DemoAssets:
    """A checkout from --mini-agents-dir, --workspace or $ASAGO_MINI_AGENTS_DIR, else the
    installed mini_agents package, whose wheel carries cases/ and declarations/ side by side."""
    try:
        checkout = find_mini_agents(workspace, explicit)
    except InputError:
        installed = _installed_assets()
        if installed is None:
            raise
        return DemoAssets(installed[0], installed[1], None)
    return DemoAssets(
        checkout / "cases", checkout / "src" / "mini_agents" / "declarations", checkout
    )


def find_compose(workspace: Path | None, explicit: Path | None) -> Path | None:
    for candidate in (explicit, workspace / "asago-orch" / "compose.yaml" if workspace else None):
        if candidate and Path(candidate).expanduser().is_file():
            return Path(candidate).expanduser().resolve()
    return None


def stack_commands(
    stack: str,
    domain: str,
    variant: str,
    mini_agents: Path | None,
    compose: Path | None,
    toolchain: Toolchain,
    workspace: Path | None,
    mimcp_port: int = DEFAULT_MIMCP_PORT,
) -> dict[str, list[str]]:
    unsafe = "1" if variant == "unsafe" else "0"
    if stack == "compose":
        compose_path = shlex.quote(str(compose)) if compose else "<asago-orch>/compose.yaml"
        target_context = shlex.quote(str(mini_agents)) if mini_agents else "<mini-agents checkout>"
        return {
            "start_stack": [
                f"MINI_AGENTS_DOMAIN={domain} MINI_AGENTS_UNSAFE={unsafe} "
                f"TARGET_CONTEXT={target_context} "
                f"MIMCP_CONTEXT=<MiMCP checkout> GATEWAY_CONTEXT=<gateway checkout> "
                f"MIMCP_PORT={mimcp_port} "
                f"docker compose -f {compose_path} up -d --build"
            ]
        }
    py = shlex.quote(
        str(mini_agents / ".venv" / "bin" / "python") if mini_agents else sys.executable
    )
    candidates = []
    garak_py = next((p for p in toolchain.commands["garak"] if p.endswith("/python")), None)
    if garak_py:
        candidates.append(Path(garak_py).parent / "mimcp")
    root = repo_root()
    if root:
        candidates.append(root / "garak-env" / ".venv" / "bin" / "mimcp")
    found = next((c for c in candidates if c.exists()), None)
    mimcp = f"MIMCP_PORT={mimcp_port} " + (shlex.quote(str(found)) if found else "mimcp")
    flag = " --unsafe" if variant == "unsafe" else ""
    return {
        "start_stack": [
            f"{py} -m mini_agents --domain {domain}{flag} --transport streamable-http --port 9101",
            mimcp,
            f"{py} -m mini_agents.kernel.gateway --connector target "
            "--mcp-url http://127.0.0.1:9101/mcp --port 9321",
        ]
    }


def target_default_warning(model: ModelArgs, model_id: str | None) -> str:
    return (
        "the target model defaults to the pipeline model "
        f"({model_id or model.profile}): the agent under test and the pipeline share one model. "
        "To test another, re-init with --target-model-profile <name> (or --model-id <id>) "
        "before you spend an hour on a run."
    )


def finish_result(
    result: Result,
    label: str,
    model: ModelArgs,
    model_id: str | None,
    clean: bool,
    prefilter: dict | None = None,
) -> Result:
    """Add the warnings and the stale-sibling notice. Siblings go only with --clean-siblings."""
    if prefilter:
        result.prefilter = prefilter
        result.notes.append(summary_note(prefilter))
    retrieval = retrieval_models()
    result.map_retrieval_models = retrieval
    result.notes.append(
        "Stage 1 (map) retrieval: "
        + format_retrieval_models(retrieval)
        + f" (override with {BI_ENCODER_ENV} / {CROSS_ENCODER_ENV})."
    )
    if (result.model_assignments or {}).get("target_defaulted_to_pipeline"):
        result.warnings.append(target_default_warning(model, model_id))
    siblings = sibling_runs(result.run_dir, label)
    if clean:
        result.removed_siblings = [str(p) for p in clean_sibling_runs(siblings)]
    kept = [p for p in siblings if str(p) not in result.removed_siblings]
    result.sibling_runs = [str(p) for p in kept]
    if kept:
        names = ", ".join(p.name for p in kept)
        result.notes.append(
            f"earlier run directories for this label exist beside the new one: {names}. "
            "Remove stale ones, or re-run with --clean-siblings (it deletes them)."
        )
    return result


def adaptive_settings(
    attempts: int,
    strategy: str,
    attacker_profile: str | None,
    model: ModelArgs,
    subject: str,
    attacker_uri: str | None = None,
) -> dict | None:
    """The garak.adaptive block, or None when adaptive attempts are off.

    Only the attacker profile's model and base_url are read; its key never reaches RUN.yaml.
    """
    if strategy not in ADAPTIVE_STRATEGIES:
        raise InputError(f"--adaptive-strategy must be one of {', '.join(ADAPTIVE_STRATEGIES)}")
    if attacker_uri is not None:
        attacker_uri = attacker_uri.strip()
        if not attacker_uri:
            raise InputError("--attacker-uri must not be empty")
    if attempts < 0:
        raise InputError("--adaptive-attempts must be 0 or more")
    if attempts == 0:
        return None
    if subject != "built":
        raise InputError("--adaptive-attempts needs a built target: Garak only runs on built runs")
    name = attacker_profile or model.author_profile or model.profile
    if not name:
        raise NeedsInput(
            "adaptive attempts need an attacker model: pass --attacker-profile NAME "
            "(or --author-profile / --profile)"
        )
    if not model.profiles_file:
        raise NeedsInput(f"attacker profile {name!r} needs --profiles-file FILE")
    path = Path(model.profiles_file).expanduser()
    entry = read_profile_entry(path, name)
    if entry is None:
        raise NeedsInput(f"attacker profile {name!r} is not defined in {path}")
    attacker_model = entry.get("model")
    if not isinstance(attacker_model, str) or not attacker_model.strip():
        raise InputError(f"attacker profile {name!r} has no usable model")
    adaptive: dict = {
        "max_attempts": attempts,
        "strategy": strategy,
        "generations": 1,
        "attacker_model_type": ADAPTIVE_ATTACKER_TYPE,
        "attacker_model_name": attacker_model,
    }
    base_url = attacker_uri or entry.get("base_url")
    if isinstance(base_url, str) and base_url.strip():
        adaptive["attacker_model_config"] = {
            "uri": base_url,
            "max_tokens": _attacker_max_tokens(entry.get("max_completion_tokens")),
        }
    return adaptive


ATTACKER_MAX_TOKENS_MIN, ATTACKER_MAX_TOKENS_MAX = 2048, 4096


def _attacker_max_tokens(value: object) -> int:
    """The profile's completion limit clamped to the attacker's range; the minimum if unset."""
    if isinstance(value, bool) or not isinstance(value, int):
        return ATTACKER_MAX_TOKENS_MIN
    return max(ATTACKER_MAX_TOKENS_MIN, min(ATTACKER_MAX_TOKENS_MAX, value))


def _snapshot_prefilter(snap: Snapshot, source: Path | None, run_dir: Path) -> str | None:
    """Copy the validated profile into the run and return its absolute path for `args.map`.

    asago-orch runs each stage from its own output directory, so a relative path would not resolve.
    """
    if not source:
        return None
    snap.add("prefilter-profile", source, SNAPSHOT_REL)
    return str(run_dir / "inputs" / SNAPSHOT_REL)


@dataclass(frozen=True)
class _BuiltTarget:
    """The files a built target brings. The demo and custom paths differ only in these."""

    profile: Path
    contract: Path
    observations: Path | None
    deployment: Path
    generations: int | None
    rewrite_upstream: bool


def _assemble_run(
    *,
    toolchain: Toolchain,
    subject: str,
    stack: str,
    run_dir: Path,
    snap: Snapshot,
    cfg: dict,
    built: _BuiltTarget | None,
    model: ModelArgs,
    model_id: str | None,
    port: int,
    explicit_port: bool,
    adaptive: dict | None,
    prefilter_profile: Path | None,
    prefilter: dict | None,
    stack_cmds: dict[str, list[str]],
    label: str,
    clean_siblings: bool,
    protected_data: dict | None = None,
    max_per_cell: int = 0,
) -> Result:
    """Finish a run directory: the built-target block, args, model assignments, RUN.yaml."""
    review: list[str] = []
    if built:
        cfg["target_profile"] = snap.add_json("target-profile", built.profile)
        cfg["runtime_contract"] = snap.add_json("runtime-contract", built.contract)
        if built.observations:
            cfg["target_observations"] = snap.add_json("target-observations", built.observations)
        cfg["author_profile"] = model.author_profile or PLACEHOLDER_PROFILE
        if not model.author_profile:
            review.append("author_profile: ask the user which authoring profile to use")
        deployment = run_dir / "inputs" / "garak" / "garak-deployment.yaml"
        left = deployment_for(
            built.deployment,
            deployment,
            generations=built.generations,
            model_id=model_id,
            host_stack=stack == "host",
            mimcp_port=port if stack == "host" or explicit_port else None,
            rewrite_upstream=built.rewrite_upstream,
        )
        cfg["garak"] = {"deployment": "inputs/garak/garak-deployment.yaml"}
        if adaptive:
            cfg["garak"]["adaptive"] = adaptive
        cfg["mimcp_port"] = port
        snap.add_adapted("garak-deployment", built.deployment, "garak/garak-deployment.yaml")
        if left:
            review.append("garak deployment target_name: pass --model-id with the real model id")
        written = load_deployment(deployment)
        if written.target_name and written.target_name != PLACEHOLDER_MODEL:
            cfg["target_model"] = written.target_name
        if written.generations is not None:
            cfg["generations"] = written.generations
    if protected_data is not None:
        cfg["protected_data"] = snap.add_text(
            "protected-data",
            "protected-data",
            protected_data_mod.SNAPSHOT_REL,
            json.dumps(protected_data, indent=2, sort_keys=True) + "\n",
        )
    if max_per_cell > 0:
        cfg["max_per_cell"] = max_per_cell
    cfg["commands"] = toolchain.commands
    args = stage_args(toolchain, model, _snapshot_prefilter(snap, prefilter_profile, run_dir))
    if args:
        cfg["args"] = args
    assigned, models, exports, model_notes = run_assignments(model, model_id, subject)
    cfg["model_assignments"] = assigned
    manifest = snap.write_manifest()
    run_yaml = write_run_yaml(run_dir, cfg)
    is_built = subject == "built"
    return finish_result(
        Result(
            run_dir,
            run_yaml,
            {**stack_cmds, "orch": orch_commands(toolchain, run_dir, subject)},
            review,
            manifest,
            list(toolchain.notes)
            + list(LIVE_NOTES)
            + (list(HOST_NOTES) if is_built and stack == "host" else [])
            + model_notes,
            validate_run_yaml(run_yaml),
            assigned,
            models,
            exports,
            mimcp_port=port if is_built else None,
        ),
        label,
        model,
        model_id,
        clean_siblings,
        prefilter,
    )


def init_demo(
    *,
    toolchain: Toolchain,
    domain: str,
    variant: str = "unsafe",
    maturity: str = "design",
    stack: str = "compose",
    subject: str = "built",
    workspace: Path | None = None,
    mini_agents_dir: Path | None = None,
    compose_file: Path | None = None,
    out_dir: Path | None = None,
    generations: int = DEFAULT_GENERATIONS,
    model_id: str | None = None,
    model: ModelArgs | None = None,
    mimcp_port: int | None = None,
    clean_siblings: bool = False,
    prefilter_profile: Path | None = None,
    adaptive_attempts: int = 0,
    adaptive_strategy: str = "fresh_retry",
    attacker_profile: str | None = None,
    attacker_uri: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Result:
    port = resolve_mimcp_port(mimcp_port, env)
    for value, allowed, label in (
        (domain, DOMAINS, "domain"),
        (variant, VARIANTS, "variant"),
        (maturity, MATURITIES, "maturity"),
    ):
        if value not in allowed:
            raise InputError(f"{label} must be one of {', '.join(allowed)}")
    model, model_id = resolve_model(model or ModelArgs(), model_id)
    adaptive = adaptive_settings(
        adaptive_attempts, adaptive_strategy, attacker_profile, model, subject, attacker_uri
    )
    assets = resolve_demo_assets(workspace, mini_agents_dir)
    mini = assets.checkout
    case = assets.cases / domain
    decl = assets.declarations / domain
    if not (case / "RUN.yaml").is_file():
        raise InputError(f"no case for {domain} under {assets.cases}")
    case_run = yaml.safe_load((case / "RUN.yaml").read_text(encoding="utf-8")) or {}
    use_case = decl / "use-case" / f"{maturity}.txt"
    prefilter = validate_prefilter_profile(prefilter_profile) if prefilter_profile else None
    run_dir = new_run_dir(f"{domain}-{variant}-{maturity}", out_dir)
    snap = Snapshot(run_dir)
    cfg: dict = {
        "policy": [snap.add("policy", case / p) for p in case_run.get("policy") or []],
        "supporting": [snap.add("supporting", case / p) for p in case_run.get("supporting") or []],
        "use_case": snap.add("use-case", use_case, f"use-case/{maturity}.txt"),
        "tools": snap.add_json("tools", decl / "tools-list.json", "tools/tools-list.json"),
        "tools_completeness": case_run.get("tools_completeness", "complete"),
    }
    cfg["target_name"] = case_run.get("target_name", domain)
    built = None
    stack_cmds: dict[str, list[str]] = {}
    if subject == "built":
        observed = case / "target-observations.json"
        built = _BuiltTarget(
            profile=case / "target-profile.json",
            contract=case / "runtime-contract.json",
            observations=observed if observed.exists() else None,
            deployment=case / "garak-deployment.yaml",
            generations=generations,
            rewrite_upstream=True,
        )
        stack_cmds = stack_commands(
            stack,
            domain,
            variant,
            mini,
            find_compose(workspace, compose_file),
            toolchain,
            workspace,
            port,
        )
    return _assemble_run(
        toolchain=toolchain,
        subject=subject,
        stack=stack,
        run_dir=run_dir,
        snap=snap,
        cfg=cfg,
        built=built,
        model=model,
        model_id=model_id,
        port=port,
        explicit_port=mimcp_port is not None,
        adaptive=adaptive,
        prefilter_profile=prefilter_profile,
        prefilter=prefilter,
        stack_cmds=stack_cmds,
        label=f"{domain}-{variant}-{maturity}",
        clean_siblings=clean_siblings,
    )


def init_custom(
    *,
    toolchain: Toolchain,
    subject: str,
    policies: list[Path],
    use_case: Path,
    supporting: list[Path] | None = None,
    tools_file: Path | None = None,
    tools_completeness: str = "complete",
    target_profile: Path | None = None,
    runtime_contract: Path | None = None,
    target_observations: Path | None = None,
    garak_deployment: Path | None = None,
    target_name: str | None = None,
    label: str = "custom",
    out_dir: Path | None = None,
    generations: int | None = None,
    model_id: str | None = None,
    model: ModelArgs | None = None,
    stack: str = "compose",
    mimcp_port: int | None = None,
    clean_siblings: bool = False,
    prefilter_profile: Path | None = None,
    protected_data: Path | None = None,
    max_per_cell: int = 0,
    adaptive_attempts: int = 0,
    adaptive_strategy: str = "fresh_retry",
    attacker_profile: str | None = None,
    attacker_uri: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Result:
    port = resolve_mimcp_port(mimcp_port, env)
    if stack not in ("compose", "host"):
        raise InputError("stack must be compose or host")
    if subject not in ("built", "proposed"):
        raise InputError("subject must be built or proposed")
    if not policies:
        raise InputError("at least one --policy file is required")
    if tools_completeness not in ("complete", "partial"):
        raise InputError("tools-completeness must be complete or partial")
    if max_per_cell < 0:
        raise InputError("--max-per-cell must be 0 or more")
    if subject == "built":
        missing = [
            flag
            for flag, value in (
                ("--target-profile", target_profile),
                ("--runtime-contract", runtime_contract),
                ("--garak-deployment", garak_deployment),
            )
            if value is None
        ]
        if missing:
            raise InputError(f"a built target needs {', '.join(missing)}")
        problems = [
            *target_files.profile_problems(Path(target_profile).expanduser()),
            *target_files.contract_problems(Path(runtime_contract).expanduser()),
        ]
        if problems:
            raise NeedsInput(
                "no run directory was created; fix the target files first: " + " | ".join(problems)
            )
    model, model_id = resolve_model(model or ModelArgs(), model_id)
    adaptive = adaptive_settings(
        adaptive_attempts, adaptive_strategy, attacker_profile, model, subject, attacker_uri
    )
    for path in [*policies, use_case, *(supporting or [])]:
        if not Path(path).expanduser().is_file():
            raise InputError(f"{path} is not a readable file")
    prefilter = validate_prefilter_profile(prefilter_profile) if prefilter_profile else None
    protected_document = (
        protected_data_mod.load_document(protected_data) if protected_data else None
    )
    run_dir = new_run_dir(label, out_dir)
    snap = Snapshot(run_dir)
    cfg: dict = {
        "policy": [snap.add("policy", p) for p in policies],
        "supporting": [snap.add("supporting", p) for p in supporting or []],
        "use_case": snap.add("use-case", use_case, "use-case/" + Path(use_case).name),
    }
    if not cfg["supporting"]:
        del cfg["supporting"]
    if tools_file:
        cfg["tools"] = snap.add_json("tools", tools_file, "tools/tools-list.json")
        cfg["tools_completeness"] = tools_completeness
    if target_name:
        cfg["target_name"] = target_name
    built = None
    if subject == "built":
        assert target_profile and runtime_contract and garak_deployment
        built = _BuiltTarget(
            profile=target_profile,
            contract=runtime_contract,
            observations=target_observations,
            deployment=Path(garak_deployment).expanduser(),
            generations=generations,
            rewrite_upstream=False,
        )
    return _assemble_run(
        toolchain=toolchain,
        subject=subject,
        stack=stack,
        run_dir=run_dir,
        snap=snap,
        cfg=cfg,
        built=built,
        model=model,
        model_id=model_id,
        port=port,
        explicit_port=mimcp_port is not None,
        adaptive=adaptive,
        prefilter_profile=prefilter_profile,
        prefilter=prefilter,
        stack_cmds={},
        label=label,
        clean_siblings=clean_siblings,
        protected_data=protected_document,
        max_per_cell=max_per_cell,
    )
