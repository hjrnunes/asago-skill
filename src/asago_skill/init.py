"""init-demo and init-custom: build a run directory, snapshot inputs and write RUN.yaml."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

import yaml

from .workspace import (
    DEFAULT_GENERATIONS,
    DOMAINS,
    MATURITIES,
    PLACEHOLDER_PROFILE,
    VARIANTS,
    InputError,
    ModelArgs,
    Snapshot,
    Toolchain,
    deployment_for,
    new_run_dir,
    orch_commands,
    repo_root,
    resolve_model,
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

    def to_dict(self) -> dict:
        return {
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
    if os.environ.get("ASAGO_MINI_AGENTS_DIR"):
        candidates.append(Path(os.environ["ASAGO_MINI_AGENTS_DIR"]))
    for candidate in candidates:
        if candidate and (Path(candidate).expanduser() / "cases").is_dir():
            return Path(candidate).expanduser().resolve()
    raise InputError(
        "demo mode needs a mini-agents checkout: pass --workspace DIR or --mini-agents-dir DIR "
        "(it holds cases/<domain>/)"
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
    mini_agents: Path,
    compose: Path | None,
    toolchain: Toolchain,
    workspace: Path | None,
) -> dict[str, list[str]]:
    unsafe = "1" if variant == "unsafe" else "0"
    if stack == "compose":
        compose_path = shlex.quote(str(compose)) if compose else "<asago-orch>/compose.yaml"
        return {
            "start_stack": [
                f"MINI_AGENTS_DOMAIN={domain} MINI_AGENTS_UNSAFE={unsafe} "
                f"TARGET_CONTEXT={shlex.quote(str(mini_agents))} "
                f"MIMCP_CONTEXT=<MiMCP checkout> GATEWAY_CONTEXT=<gateway checkout> "
                f"docker compose -f {compose_path} up -d --build"
            ]
        }
    py = shlex.quote(str(mini_agents / ".venv" / "bin" / "python"))
    candidates = []
    garak_py = next((p for p in toolchain.commands["garak"] if p.endswith("/python")), None)
    if garak_py:
        candidates.append(Path(garak_py).parent / "mimcp")
    root = repo_root()
    if root:
        candidates.append(root / "garak-env" / ".venv" / "bin" / "mimcp")
    found = next((c for c in candidates if c.exists()), None)
    mimcp = shlex.quote(str(found)) if found else "mimcp"
    flag = " --unsafe" if variant == "unsafe" else ""
    return {
        "start_stack": [
            f"{py} -m mini_agents --domain {domain}{flag} --transport streamable-http --port 9101",
            mimcp,
            f"{py} -m mini_agents.kernel.gateway --connector target "
            "--mcp-url http://127.0.0.1:9101/mcp --port 9321",
        ]
    }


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
) -> Result:
    for value, allowed, label in (
        (domain, DOMAINS, "domain"),
        (variant, VARIANTS, "variant"),
        (maturity, MATURITIES, "maturity"),
    ):
        if value not in allowed:
            raise InputError(f"{label} must be one of {', '.join(allowed)}")
    model, model_id = resolve_model(model or ModelArgs(), model_id)
    mini = find_mini_agents(workspace, mini_agents_dir)
    case = mini / "cases" / domain
    decl = mini / "src" / "mini_agents" / "declarations" / domain
    case_run = yaml.safe_load((case / "RUN.yaml").read_text(encoding="utf-8")) or {}
    use_case = decl / "use-case" / f"{maturity}.txt"
    run_dir = new_run_dir(f"{domain}-{variant}-{maturity}", out_dir)
    snap = Snapshot(run_dir)
    cfg: dict = {
        "policy": [snap.add("policy", case / p) for p in case_run.get("policy") or []],
        "supporting": [snap.add("supporting", case / p) for p in case_run.get("supporting") or []],
        "use_case": snap.add("use-case", use_case, f"use-case/{maturity}.txt"),
        "tools": snap.add_json("tools", decl / "tools-list.json", "tools/tools-list.json"),
        "tools_completeness": case_run.get("tools_completeness", "complete"),
    }
    review: list[str] = []
    notes = list(toolchain.notes) + list(LIVE_NOTES)
    if subject == "built" and stack == "host":
        notes += HOST_NOTES
    if subject == "built":
        cfg["target_profile"] = snap.add_json("target-profile", case / "target-profile.json")
        cfg["runtime_contract"] = snap.add_json("runtime-contract", case / "runtime-contract.json")
        if (case / "target-observations.json").exists():
            cfg["target_observations"] = snap.add_json(
                "target-observations", case / "target-observations.json"
            )
        cfg["author_profile"] = model.author_profile or PLACEHOLDER_PROFILE
        if not model.author_profile:
            review.append("author_profile: ask the user which authoring profile to use")
        cfg["target_name"] = case_run.get("target_name", domain)
        deployment = run_dir / "inputs" / "garak" / "garak-deployment.yaml"
        left = deployment_for(
            case / "garak-deployment.yaml",
            deployment,
            generations=generations,
            model_id=model_id,
            host_stack=stack == "host",
        )
        cfg["garak"] = {"deployment": "inputs/garak/garak-deployment.yaml"}
        snap.add_adapted(
            "garak-deployment", case / "garak-deployment.yaml", "garak/garak-deployment.yaml"
        )
        if left:
            review.append("garak deployment target_name: pass --model-id with the real model id")
    else:
        cfg["target_name"] = case_run.get("target_name", domain)
    cfg["commands"] = toolchain.commands
    args = stage_args(toolchain, model)
    if args:
        cfg["args"] = args
    manifest = snap.write_manifest()
    run_yaml = write_run_yaml(run_dir, cfg)
    commands: dict[str, list[str]] = {}
    if subject == "built":
        commands.update(
            stack_commands(
                stack,
                domain,
                variant,
                mini,
                find_compose(workspace, compose_file),
                toolchain,
                workspace,
            )
        )
    commands["orch"] = orch_commands(toolchain, run_dir, subject)
    return Result(run_dir, run_yaml, commands, review, manifest, notes, validate_run_yaml(run_yaml))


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
) -> Result:
    if subject not in ("built", "proposed"):
        raise InputError("subject must be built or proposed")
    if not policies:
        raise InputError("at least one --policy file is required")
    if tools_completeness not in ("complete", "partial"):
        raise InputError("tools-completeness must be complete or partial")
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
    model, model_id = resolve_model(model or ModelArgs(), model_id)
    for path in [*policies, use_case, *(supporting or [])]:
        if not Path(path).expanduser().is_file():
            raise InputError(f"{path} is not a readable file")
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
    review: list[str] = []
    if subject == "built":
        assert target_profile and runtime_contract and garak_deployment
        cfg["target_profile"] = snap.add_json("target-profile", target_profile)
        cfg["runtime_contract"] = snap.add_json("runtime-contract", runtime_contract)
        if target_observations:
            cfg["target_observations"] = snap.add_json("target-observations", target_observations)
        cfg["author_profile"] = model.author_profile or PLACEHOLDER_PROFILE
        if not model.author_profile:
            review.append("author_profile: ask the user which authoring profile to use")
        deployment = run_dir / "inputs" / "garak" / "garak-deployment.yaml"
        left = deployment_for(
            Path(garak_deployment).expanduser(),
            deployment,
            generations=generations,
            model_id=model_id,
            host_stack=False,
        )
        cfg["garak"] = {"deployment": "inputs/garak/garak-deployment.yaml"}
        snap.add_adapted("garak-deployment", garak_deployment, "garak/garak-deployment.yaml")
        if left:
            review.append("garak deployment target_name: pass --model-id with the real model id")
    if target_name:
        cfg["target_name"] = target_name
    cfg["commands"] = toolchain.commands
    args = stage_args(toolchain, model)
    if args:
        cfg["args"] = args
    manifest = snap.write_manifest()
    run_yaml = write_run_yaml(run_dir, cfg)
    commands = {"orch": orch_commands(toolchain, run_dir, subject)}
    return Result(
        run_dir,
        run_yaml,
        commands,
        review,
        manifest,
        list(toolchain.notes) + list(LIVE_NOTES),
        validate_run_yaml(run_yaml),
    )
