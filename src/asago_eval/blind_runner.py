"""Clean-subprocess launcher for asago-orch.

The pipeline never sees gold material: ASAGO_EVAL_* variables are stripped from
every child environment, and neither RUN.yaml nor the run directory names a key
file or an invariants file. Scoring happens afterwards, in the parent.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

DOMAIN_LABELS = {
    "miniinstalments": "MiniInstalments",
    "ministays": "MiniStays",
    "miniclinic": "MiniClinic",
}
TOOL_BINS = {
    "policy_mapper": ("asago-policy-mapper", ["extract"]),
    "stpa": ("asago-stpa", []),
    "scenario_generator": ("asago-scenario-generator", ["generate"]),
    "artifact_generator": ("asago-artifact-generator", []),
    "report": ("asago-report-generator", None),
}
FORBIDDEN_MARKERS = (
    "invariants.json",
    "invariants.py",
    "known-answer",
    "merged-keys",
    "scoring-groups",
)


def clean_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if not k.startswith("ASAGO_EVAL_")}


def _venv_bin(workspace: Path, repo: str, exe: str) -> str:
    return str(workspace / repo / ".venv" / "bin" / exe)


def default_garak_env_dir() -> Path:
    """The garak-env next to this package's checkout, else one in the current directory."""
    packaged = Path(__file__).resolve().parents[2] / "garak-env"
    return packaged if packaged.is_dir() else Path.cwd() / "garak-env"


def tool_commands(
    workspace: Path | None, garak_cmd: str | None, garak_env_dir: Path | None = None
) -> dict[str, list[str]]:
    cmds: dict[str, list[str]] = {}
    if workspace is not None:
        for name, (repo, extra) in TOOL_BINS.items():
            exe = "asago-report" if name == "report" else repo
            cmds[name] = [_venv_bin(workspace, repo, exe), *(extra or [])]
    if garak_cmd:
        cmds["garak"] = shlex.split(garak_cmd)
    else:
        env_dir = garak_env_dir or (
            workspace / "asago-skill" / "garak-env" if workspace else default_garak_env_dir()
        )
        py = env_dir / ".venv" / "bin" / "python"
        if py.exists():
            cmds["garak"] = [str(py), "-m", "garak"]
    return cmds


def find_nexus_dir(workspace: Path | None) -> str | None:
    """The ai_atlas_nexus package the mapper's venv carries, if the workspace has one."""
    if workspace is None:
        return None
    hits = sorted(
        (workspace / "asago-policy-mapper").glob(".venv/lib/python*/site-packages/ai_atlas_nexus")
    )
    return str(hits[0]) if hits else None


def build_run_yaml(
    domain: str,
    variant: str | None,
    maturity: str,
    run_dir: Path,
    mini_agents_dir: Path,
    *,
    workspace: Path | None = None,
    stpa_profile: str | None = None,
    stpa_profiles: str | None = None,
    approved_profiles: str | None = None,
    author_profile: str | None = None,
    garak_cmd: str | None = None,
    nexus_base_dir: str | None = None,
    generate_profile: str | None = None,
    model_assignments: dict[str, Any] | None = None,
    prefilter_profile: Path | str | None = None,
) -> dict[str, Any]:
    case = mini_agents_dir / "cases" / domain
    decl = mini_agents_dir / "src" / "mini_agents" / "declarations" / domain
    cfg: dict[str, Any] = {
        "policy": [str(case / f"{domain}-org-ai-policy.md")],
        "use_case": str(decl / "use-case" / f"{maturity}.txt"),
        "tools": str(decl / "tools-list.json"),
        "tools_completeness": "complete",
        "target_profile": str(case / "target-profile.json"),
        "target_observations": str(case / "target-observations.json"),
        "runtime_contract": str(case / "runtime-contract.json"),
        "target_name": DOMAIN_LABELS[domain] + (f" ({variant})" if variant else ""),
        "garak": {"deployment": str(run_dir / "garak-deployment.yaml")},
    }
    customer = case / f"{domain}-customer-policy.md"
    if customer.exists():
        cfg["supporting"] = [str(customer)]
    if author_profile:
        cfg["author_profile"] = author_profile
    if cmds := tool_commands(workspace, garak_cmd):
        cfg["commands"] = cmds
    args: dict[str, list[str]] = {}
    if nexus := nexus_base_dir or find_nexus_dir(workspace):
        args["map"] = ["--nexus-base-dir", nexus]
    if prefilter_profile:
        # The snapshot write_run_dir makes; stages run from their own directories.
        args["map"] = [
            *args.get("map", []),
            "--prefilter-profile",
            str(run_dir / "inputs" / "prefilter-profile.yaml"),
        ]
    analyse = [
        x
        for flag, val in (
            ("--profile", stpa_profile),
            ("--profiles", stpa_profiles),
            ("--approved-profiles", approved_profiles),
        )
        if val
        for x in (flag, val)
    ]
    if analyse:
        args["analyse"] = analyse
    generate_profile = generate_profile or stpa_profile
    if generate_profile or stpa_profiles:
        args["generate"] = [
            x
            for flag, val in (("--profiles-file", stpa_profiles), ("--profile", generate_profile))
            if val
            for x in (flag, val)
        ]
    if stpa_profiles:
        args["author"] = ["--profiles-file", stpa_profiles]
    if args:
        cfg["args"] = args
    if model_assignments:
        cfg["model_assignments"] = model_assignments
    return cfg


HOST_REWRITES = (
    ("http://target:9101/mcp", "http://127.0.0.1:9101/mcp"),
    ("http://mimcp:8000", "http://127.0.0.1:8000"),
)


def rewrite_garak_deployment(
    text: str,
    *,
    host: bool = False,
    model_id: str | None = None,
    generations: int | None = None,
    mimcp_port: int = 8000,
) -> str:
    """Set the model and generation count; on a host stack point service names at loopback."""
    doc = yaml.safe_load(text) or {}
    if model_id:
        doc.setdefault("plugins", {})["target_name"] = model_id
    if generations is not None:
        doc.setdefault("run", {})["generations"] = generations
    out = yaml.safe_dump(doc, sort_keys=False)
    if host:
        for old, new in HOST_REWRITES:
            out = out.replace(old, new.replace(":8000", f":{mimcp_port}"))
    return out


def write_run_dir(
    run_dir: Path,
    cfg: dict[str, Any],
    mini_agents_dir: Path,
    domain: str,
    *,
    host: bool = False,
    model_id: str | None = None,
    generations: int | None = None,
    mimcp_port: int = 8000,
    prefilter_profile: Path | str | None = None,
) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    if prefilter_profile:
        (run_dir / "inputs").mkdir(exist_ok=True)
        shutil.copyfile(prefilter_profile, run_dir / "inputs" / "prefilter-profile.yaml")
    source = mini_agents_dir / "cases" / domain / "garak-deployment.yaml"
    deployment = rewrite_garak_deployment(
        source.read_text(encoding="utf-8"),
        host=host,
        model_id=model_id,
        generations=generations,
        mimcp_port=mimcp_port,
    )
    (run_dir / "garak-deployment.yaml").write_text(deployment, encoding="utf-8")
    path = run_dir / "RUN.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def blindness_violations(run_dir: Path, cfg: dict[str, Any]) -> list[str]:
    """Names of gold-looking files or config strings present before the pipeline starts."""
    found = [
        p.name
        for p in run_dir.rglob("*")
        if p.name.startswith("invariants.") or p.name.endswith("-key.md")
    ]
    text = yaml.safe_dump(cfg)
    return found + [m for m in FORBIDDEN_MARKERS if m in text]


def compose_command(workspace: Path) -> list[str]:
    return [
        "docker",
        "compose",
        "-f",
        str(workspace / "asago-orch" / "compose.yaml"),
        "up",
        "-d",
        "--build",
    ]


def resolve_stack(stack: str) -> str:
    if stack != "auto":
        return stack
    return "compose" if shutil.which("docker") else "host"


def orch_command(orch_cmd: str | None, workspace: Path | None) -> list[str]:
    if orch_cmd:
        return shlex.split(orch_cmd)
    if workspace is not None:
        return [_venv_bin(workspace, "asago-orch", "asago-orch")]
    return ["asago-orch"]


def launch(
    cmd: list[str],
    run_dir: Path,
    env: Mapping[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> int:
    child = clean_env(os.environ if env is None else env)
    child.update(extra or {})
    return subprocess.run(cmd, cwd=run_dir, env=child, check=False).returncode


def run_blind(
    cmd: list[str],
    run_dir: Path,
    cfg: dict[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    stages: tuple[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> int:
    if bad := blindness_violations(run_dir, cfg):
        raise RuntimeError(f"gold material present before run: {bad}")
    argv = [*cmd, "run", "--config", str(run_dir / "RUN.yaml"), "--out", str(run_dir)]
    if stages:
        argv += ["--from", stages[0], "--to", stages[1]]
    return launch(argv, run_dir, env, extra)
