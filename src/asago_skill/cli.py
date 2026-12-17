"""asago-skill: plan, doctor, setup, discover-models, configure-profile, export-env, init-demo,
init-custom, list-targets, init-target, scaffold-mcp.

Every command prints readable text, then one JSON summary on the last stdout line
(--json prints only that line). Exit codes: 0 done, 2 needs your review or input,
3 blocked by a preflight or input problem, 1 unexpected failure.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import typer
from typer.core import TyperCommand

from . import doctor as doctor_mod
from . import init as init_mod
from . import mcp_scaffold, plan, profiles, real_world, setup_cmd, target_files
from .workspace import (
    DEFAULT_GENERATIONS,
    InputError,
    ModelArgs,
    NeedsInput,
    repo_root,
    resolve_jobs,
    resolve_mimcp_port,
    resolve_toolchain,
)

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)

JsonOpt = typer.Option(False, "--json", help="Print only the JSON summary.")
MimcpPortOpt = typer.Option(
    None, "--mimcp-port", help="MiMCP port (default: $MIMCP_PORT, else 8000)."
)
CleanSiblingsOpt = typer.Option(
    False,
    "--clean-siblings",
    help="Delete earlier run directories of the same label beside the new one (never implicit).",
)
PrefilterOpt = typer.Option(
    None,
    "--prefilter-profile",
    help="Opt in to the map prefilter: a YAML profile (provider http, jev, openai, gemini or "
    "laya). Validated first, snapshotted into the run, never holds a key.",
)
WorkspaceOpt = typer.Option(None, "--workspace", help="Use <DIR>/<repo>/.venv/bin/* tools.")


def _emit(lines: list[str], summary: dict, as_json: bool) -> None:
    if not as_json:
        for line in lines:
            typer.echo(line)
    typer.echo(json.dumps(summary, sort_keys=True))


def _guard(fn: Callable[[], int]) -> None:
    try:
        code = fn()
    except NeedsInput as exc:
        typer.echo(json.dumps({"status": "needs_input", "exit_code": 2, "error": str(exc)}))
        raise typer.Exit(2) from exc
    except InputError as exc:
        typer.echo(json.dumps({"status": "blocked", "exit_code": 3, "error": str(exc)}))
        raise typer.Exit(3) from exc
    except mcp_scaffold.McpError as exc:
        typer.echo(json.dumps({"status": "blocked", "exit_code": 3, "error": str(exc)}))
        raise typer.Exit(3) from exc
    except typer.Exit:
        raise
    except Exception as exc:  # the contract: one JSON line and exit 1
        typer.echo(
            json.dumps(
                {"status": "error", "exit_code": 1, "error": type(exc).__name__ + ": " + str(exc)}
            )
        )
        raise typer.Exit(1) from exc
    raise typer.Exit(code)


def _choice(value: str, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise InputError(f"{label} must be one of {', '.join(allowed)}")
    return value


@app.command("plan")
def plan_cmd(
    mode: str = typer.Option(..., "--mode", help="demo, custom or real-world"),
    subject: str = typer.Option(..., "--subject", help="built or proposed"),
    json_only: bool = JsonOpt,
) -> None:
    """Print the deterministic plan. Paste it verbatim before asking anything."""

    def run() -> int:
        _choice(mode, plan.MODES, "mode")
        _choice(subject, plan.SUBJECTS, "subject")
        text = plan.render_plan(mode, subject)
        _emit(
            text.rstrip("\n").split("\n"),
            {"command": "plan", "mode": mode, "subject": subject, "status": "ok", "exit_code": 0},
            json_only,
        )
        return 0

    _guard(run)


@app.command("doctor")
def doctor_cmd(
    workspace: Path | None = WorkspaceOpt,
    subject: str = typer.Option("built", "--subject", help="built or proposed"),
    mode: str = typer.Option("custom", "--mode", help="demo, custom or real-world"),
    stack: str = typer.Option("auto", "--stack", help="auto, compose or host"),
    mini_agents_dir: Path | None = typer.Option(None, "--mini-agents-dir"),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd", help="e.g. 'python -m garak'"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    approved_profiles: str | None = typer.Option(None, "--approved-profiles"),
    profiles_file: str | None = typer.Option(None, "--profiles-file"),
    stpa_profile: str | None = typer.Option(None, "--stpa-profile", help="Analyse profile."),
    profile: str | None = typer.Option(
        None, "--profile", "--pipeline-profile", help="Default profile of every pipeline stage."
    ),
    map_profile: str | None = typer.Option(None, "--map-profile"),
    generate_profile: str | None = typer.Option(None, "--generate-profile"),
    author_profile: str | None = typer.Option(None, "--author-profile"),
    target_model_profile: str | None = typer.Option(None, "--target-model-profile"),
    run_yaml: Path | None = typer.Option(
        None, "--run-yaml", help="Read commands, profiles and profile files from a RUN.yaml."
    ),
    prefilter_profile: Path | None = PrefilterOpt,
    target_profile: Path | None = typer.Option(
        None, "--target-profile", help="Validate this execution-target-profile-v1 file."
    ),
    runtime_contract: Path | None = typer.Option(
        None, "--runtime-contract", help="Validate this artifact-runtime-contract-v1 file."
    ),
    check_ports: bool = typer.Option(
        False, "--check-ports", help="Probe the gateway :9321, MiMCP (:8000 by default), :9101."
    ),
    mimcp_port: int | None = MimcpPortOpt,
    json_only: bool = JsonOpt,
) -> None:
    """Check tools, Garak plugins, the stack, env var names and approved profiles."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        _choice(mode, plan.MODES, "mode")
        _choice(stack, ("auto", "compose", "host"), "stack")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
        profile_name = stpa_profile or profile
        resolved = resolve_jobs(
            profile, stpa_profile, map_profile, generate_profile, author_profile
        )
        jobs = {
            "map": resolved["map"],
            "generate": resolved["generate"],
            "author": resolved["author"],
            "target": target_model_profile,
        }
        profiles = profiles_file
        approved = approved_profiles
        run_port = None
        run_ports = None
        run_adaptive = None
        defaulted = False
        tp_file, rc_file = target_profile, runtime_contract
        prefilter = prefilter_profile
        if run_yaml:
            settings = doctor_mod.run_yaml_settings(run_yaml)
            for key, value in settings["commands"].items():
                if key in chain.commands and not (key == "garak" and garak_cmd):
                    chain.commands[key] = value
            found = settings["profiles"]
            profile_name = profile_name or found.get("stpa")
            jobs = {job: jobs[job] or found.get(job) for job in jobs}
            profiles = profiles or settings["profiles_file"]
            approved = approved or settings["approved_profiles"]
            run_port = settings["mimcp_port"]
            run_ports = settings["ports"]
            run_adaptive = settings["adaptive"]
            defaulted = settings["target_defaulted"]
            tp_file = tp_file or (
                Path(settings["target_profile"]) if settings["target_profile"] else None
            )
            rc_file = rc_file or (
                Path(settings["runtime_contract"]) if settings["runtime_contract"] else None
            )
            if prefilter is None and settings["prefilter_profile"]:
                prefilter = Path(settings["prefilter_profile"])
        root = repo_root()
        try:
            assets = init_mod.resolve_demo_assets(workspace, mini_agents_dir)
            mini = assets.checkout or assets.cases.parent
        except InputError:
            mini = None
        report = doctor_mod.run_doctor(
            toolchain=chain,
            subject=subject,
            stack=stack,
            mode=mode,
            mini_agents=mini,
            garak_env=root / "garak-env" if root else None,
            approved_profiles=approved,
            profiles_file=profiles,
            stpa_profile=profile_name,
            job_profiles=jobs,
            check_ports=check_ports,
            mimcp_port=resolve_mimcp_port(mimcp_port, {}) if mimcp_port else None,
            run_yaml_mimcp_port=run_port,
            run_yaml_ports=run_ports,
            target_defaulted=defaulted,
            prefilter_profile=prefilter,
            target_profile=tp_file,
            runtime_contract=rc_file,
            run_yaml_adaptive=run_adaptive,
        )
        summary = report.to_dict()
        marks = {
            doctor_mod.OK: "ok     ",
            doctor_mod.REVIEW: "INPUT  ",
            doctor_mod.BLOCKED: "BLOCKED",
        }
        lines = [
            f"{marks[c.status]} {c.name}: {c.detail}"
            + (f"  -> {c.fix}" if c.fix and c.status != doctor_mod.OK else "")
            for c in report.checks
        ]
        lines.append(f"doctor: {summary['status']}")
        _emit(lines, summary, json_only)
        return report.exit_code

    _guard(run)


def _finish(command: str, result: init_mod.Result, json_only: bool, extra: dict) -> int:
    summary = {
        "command": command,
        "status": "needs_review" if result.needs_review else "ok",
        "exit_code": 2 if result.needs_review else 0,
        **result.to_dict(),
        **extra,
    }
    lines = [f"run directory: {result.run_dir}", f"RUN.yaml: {result.run_yaml}"]
    for name, cmds in result.commands.items():
        lines.append(f"{name}:")
        lines += [f"  {c}" for c in cmds]
    if result.model_assignments:
        jobs = {
            k: v for k, v in result.model_assignments.items() if k != "target_defaulted_to_pipeline"
        }
        lines.append(
            "models: "
            + ", ".join(
                f"{job}={name or '-'}"
                + (f" ({result.models[job]})" if result.models.get(job) else "")
                for job, name in jobs.items()
            )
        )
    for job, cmd in (result.env_exports or {}).items():
        lines += [f"export the {job} model (prints nothing):", f"  {cmd}"]
    lines += [f"WARNING: {w}" for w in result.warnings]
    lines += [f"removed stale run directory: {p}" for p in result.removed_siblings]
    lines += [f"note: {n}" for n in result.notes]
    lines += [f"REVIEW: {r}" for r in result.needs_review]
    _emit(lines, summary, json_only)
    return summary["exit_code"]


@app.command("init-demo")
def init_demo_cmd(
    domain: str = typer.Option(..., "--domain", help="miniinstalments, ministays or miniclinic"),
    variant: str = typer.Option("unsafe", "--variant", help="unsafe or safe"),
    maturity: str = typer.Option("design", "--maturity", help="pitch, design or production"),
    subject: str = typer.Option("built", "--subject", help="built or proposed"),
    stack: str = typer.Option("auto", "--stack", help="auto, compose or host"),
    workspace: Path | None = WorkspaceOpt,
    mini_agents_dir: Path | None = typer.Option(None, "--mini-agents-dir"),
    compose_file: Path | None = typer.Option(None, "--compose-file"),
    out_dir: Path | None = typer.Option(None, "--out-dir"),
    generations: int = typer.Option(DEFAULT_GENERATIONS, "--generations"),
    model_id: str | None = typer.Option(None, "--model-id", help="Garak target model id."),
    stpa_profile: str | None = typer.Option(None, "--stpa-profile"),
    stpa_profiles: str | None = typer.Option(None, "--stpa-profiles"),
    approved_profiles: str | None = typer.Option(None, "--approved-profiles"),
    author_profile: str | None = typer.Option(None, "--author-profile"),
    profiles_file: str | None = typer.Option(None, "--profiles-file"),
    max_workers: int | None = typer.Option(None, "--max-workers"),
    profile: str | None = typer.Option(
        None,
        "--profile",
        "--pipeline-profile",
        help="Default profile of map, analyse, generate and author; also the target model "
        "unless --target-model-profile or --model-id is given.",
    ),
    map_profile: str | None = typer.Option(None, "--map-profile"),
    generate_profile: str | None = typer.Option(None, "--generate-profile"),
    target_model_profile: str | None = typer.Option(
        None,
        "--target-model-profile",
        help="Profile whose model backs the target agent under test (built runs).",
    ),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    mimcp_port: int | None = MimcpPortOpt,
    clean_siblings: bool = CleanSiblingsOpt,
    adaptive_attempts: int = typer.Option(
        0,
        "--adaptive-attempts",
        help="Adaptive attacker retries per scenario (built runs). 0 leaves garak.adaptive out.",
    ),
    adaptive_strategy: str = typer.Option(
        "fresh_retry", "--adaptive-strategy", help="fresh_retry or multi_turn_otsr."
    ),
    attacker_profile: str | None = typer.Option(
        None,
        "--attacker-profile",
        help="Profile of the adaptive attacker model. Default: the author or pipeline profile.",
    ),
    attacker_uri: str | None = typer.Option(
        None,
        "--attacker-uri",
        help="Attacker base URL for garak.adaptive, instead of the attacker profile's base_url.",
    ),
    prefilter_profile: Path | None = PrefilterOpt,
    json_only: bool = JsonOpt,
) -> None:
    """Create an isolated run directory and RUN.yaml for a bundled mini-agents case."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        _choice(stack, ("auto", "compose", "host"), "stack")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
        chosen = doctor_mod.choose_stack(stack, doctor_mod.Probes())
        result = init_mod.init_demo(
            toolchain=chain,
            domain=domain,
            variant=variant,
            maturity=maturity,
            stack=chosen,
            subject=subject,
            workspace=workspace,
            mini_agents_dir=mini_agents_dir,
            compose_file=compose_file,
            out_dir=out_dir,
            generations=generations,
            model_id=model_id,
            model=ModelArgs(
                stpa_profile=stpa_profile,
                stpa_profiles=stpa_profiles,
                approved_profiles=approved_profiles,
                author_profile=author_profile,
                profiles_file=profiles_file,
                max_workers=max_workers,
                profile=profile,
                map_profile=map_profile,
                generate_profile=generate_profile,
                target_model_profile=target_model_profile,
            ),
            mimcp_port=mimcp_port,
            clean_siblings=clean_siblings,
            prefilter_profile=prefilter_profile,
            adaptive_attempts=adaptive_attempts,
            adaptive_strategy=adaptive_strategy,
            attacker_profile=attacker_profile,
            attacker_uri=attacker_uri,
            env=os.environ,
        )
        return _finish("init-demo", result, json_only, {"stack": chosen, "subject": subject})

    _guard(run)


@app.command("init-custom")
def init_custom_cmd(
    subject: str = typer.Option(..., "--subject", help="proposed or built"),
    policy: list[Path] = typer.Option(..., "--policy", help="Policy document (repeatable)."),
    use_case: Path = typer.Option(..., "--use-case"),
    supporting: list[Path] = typer.Option([], "--supporting"),
    tools_file: Path | None = typer.Option(None, "--tools"),
    tools_completeness: str = typer.Option("complete", "--tools-completeness"),
    target_profile: Path | None = typer.Option(None, "--target-profile"),
    runtime_contract: Path | None = typer.Option(None, "--runtime-contract"),
    target_observations: Path | None = typer.Option(None, "--target-observations"),
    garak_deployment: Path | None = typer.Option(None, "--garak-deployment"),
    stack: str = typer.Option("auto", "--stack", help="auto, compose or host"),
    target_name: str | None = typer.Option(None, "--target-name"),
    label: str = typer.Option("custom", "--label"),
    workspace: Path | None = WorkspaceOpt,
    out_dir: Path | None = typer.Option(None, "--out-dir"),
    generations: int | None = typer.Option(None, "--generations"),
    model_id: str | None = typer.Option(None, "--model-id"),
    stpa_profile: str | None = typer.Option(None, "--stpa-profile"),
    stpa_profiles: str | None = typer.Option(None, "--stpa-profiles"),
    approved_profiles: str | None = typer.Option(None, "--approved-profiles"),
    author_profile: str | None = typer.Option(None, "--author-profile"),
    profiles_file: str | None = typer.Option(None, "--profiles-file"),
    max_workers: int | None = typer.Option(None, "--max-workers"),
    profile: str | None = typer.Option(
        None,
        "--profile",
        "--pipeline-profile",
        help="Default profile of map, analyse, generate and author; also the target model "
        "unless --target-model-profile or --model-id is given.",
    ),
    map_profile: str | None = typer.Option(None, "--map-profile"),
    generate_profile: str | None = typer.Option(None, "--generate-profile"),
    target_model_profile: str | None = typer.Option(
        None,
        "--target-model-profile",
        help="Profile whose model backs the target agent under test (built runs).",
    ),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    mimcp_port: int | None = MimcpPortOpt,
    clean_siblings: bool = CleanSiblingsOpt,
    adaptive_attempts: int = typer.Option(
        0,
        "--adaptive-attempts",
        help="Adaptive attacker retries per scenario (built runs). 0 leaves garak.adaptive out.",
    ),
    adaptive_strategy: str = typer.Option(
        "fresh_retry", "--adaptive-strategy", help="fresh_retry or multi_turn_otsr."
    ),
    attacker_profile: str | None = typer.Option(
        None,
        "--attacker-profile",
        help="Profile of the adaptive attacker model. Default: the author or pipeline profile.",
    ),
    attacker_uri: str | None = typer.Option(
        None,
        "--attacker-uri",
        help="Attacker base URL for garak.adaptive, instead of the attacker profile's base_url.",
    ),
    prefilter_profile: Path | None = PrefilterOpt,
    protected_data: Path | None = typer.Option(
        None,
        "--protected-data",
        help="A protected-data-v1 JSON or YAML file naming the values a reply must never "
        "contain. Validated first, snapshotted to inputs/protected-data.json, wired as "
        "protected_data in RUN.yaml.",
    ),
    json_only: bool = JsonOpt,
) -> None:
    """Snapshot your own inputs (with SHA-256) into a fresh run directory and write RUN.yaml."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        _choice(stack, ("auto", "compose", "host"), "stack")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
        chosen = doctor_mod.choose_stack(stack, doctor_mod.Probes())
        result = init_mod.init_custom(
            toolchain=chain,
            subject=subject,
            policies=policy,
            use_case=use_case,
            supporting=supporting,
            tools_file=tools_file,
            tools_completeness=tools_completeness,
            target_profile=target_profile,
            runtime_contract=runtime_contract,
            target_observations=target_observations,
            garak_deployment=garak_deployment,
            stack=chosen,
            target_name=target_name,
            label=label,
            out_dir=out_dir,
            generations=generations,
            model_id=model_id,
            model=ModelArgs(
                stpa_profile=stpa_profile,
                stpa_profiles=stpa_profiles,
                approved_profiles=approved_profiles,
                author_profile=author_profile,
                profiles_file=profiles_file,
                max_workers=max_workers,
                profile=profile,
                map_profile=map_profile,
                generate_profile=generate_profile,
                target_model_profile=target_model_profile,
            ),
            mimcp_port=mimcp_port,
            clean_siblings=clean_siblings,
            prefilter_profile=prefilter_profile,
            protected_data=protected_data,
            adaptive_attempts=adaptive_attempts,
            adaptive_strategy=adaptive_strategy,
            attacker_profile=attacker_profile,
            attacker_uri=attacker_uri,
            env=os.environ,
        )
        return _finish("init-custom", result, json_only, {"subject": subject, "stack": chosen})

    _guard(run)


@app.command("list-targets")
def list_targets_cmd(json_only: bool = JsonOpt) -> None:
    """List the packaged real-world Docker targets."""

    def run() -> int:
        found = real_world.list_targets()
        lines = []
        for t in found:
            lines.append(f"{t.name}: {t.domain}, {t.tool_count} tools, Docker required")
            lines.append(f"  {t.summary}")
            if t.starter_recommended:
                lines.append("  recommended starter")
            if t.paired_control:
                lines.append(f"  paired control: {t.paired_control}")
            if t.licence_notice:
                lines.append(f"  licence notice: {t.licence_notice}")
        _emit(
            lines,
            {
                "command": "list-targets",
                "status": "ok",
                "exit_code": 0,
                "targets": [t.to_dict() for t in found],
            },
            json_only,
        )
        return 0

    _guard(run)


@app.command("init-target")
def init_target_cmd(
    target: str = typer.Option(
        ..., "--target", help="agent-desk, chatwoot-captain, nao, healthcare or all"
    ),
    out: Path = typer.Option(..., "--out", help="Run directory (all: parent of one per target)."),
    subject: str = typer.Option("built", "--subject", help="built or proposed"),
    model_id: str | None = typer.Option(None, "--model-id"),
    approved_profiles_file: str | None = typer.Option(None, "--approved-profiles-file"),
    profiles_file: str | None = typer.Option(None, "--profiles-file"),
    author_profile: str | None = typer.Option(None, "--author-profile"),
    profile: str | None = typer.Option(
        None, "--profile", "--pipeline-profile", help="Default profile of every pipeline stage."
    ),
    target_model_profile: str | None = typer.Option(None, "--target-model-profile"),
    max_per_cell: int = typer.Option(
        0, "--max-per-cell", help="Keep at most N exports per (tool, delivery) cell; 0 keeps all."
    ),
    no_protected_data: bool = typer.Option(
        False, "--no-protected-data", help="Do not wire the target's protected-data.json."
    ),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    workspace: Path | None = WorkspaceOpt,
    adaptive_attempts: int = typer.Option(0, "--adaptive-attempts"),
    adaptive_strategy: str = typer.Option("fresh_retry", "--adaptive-strategy"),
    attacker_profile: str | None = typer.Option(None, "--attacker-profile"),
    attacker_uri: str | None = typer.Option(None, "--attacker-uri"),
    prefilter_profile: Path | None = PrefilterOpt,
    json_only: bool = JsonOpt,
) -> None:
    """Create run directories for the packaged real-world targets (a wrapper of init-custom)."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        _choice(target, (*real_world.TARGETS, "all"), "target")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
        model = ModelArgs(
            approved_profiles=approved_profiles_file,
            author_profile=author_profile,
            profiles_file=profiles_file,
            profile=profile,
            target_model_profile=target_model_profile,
        )
        entries: list[dict] = []
        code = 0
        for t in real_world.selected(target):
            dest = out / t.name if target == "all" else out
            result, extra = real_world.init_target(
                toolchain=chain,
                target=t,
                out_dir=dest,
                subject=subject,
                model=model,
                model_id=model_id,
                protected_data=not no_protected_data,
                max_per_cell=max_per_cell,
                adaptive_attempts=adaptive_attempts,
                adaptive_strategy=adaptive_strategy,
                attacker_profile=attacker_profile,
                attacker_uri=attacker_uri,
                prefilter_profile=prefilter_profile,
                env=os.environ,
            )
            entry = {
                "command": "init-target",
                "status": "needs_review" if result.needs_review else "ok",
                "exit_code": 2 if result.needs_review else 0,
                **result.to_dict(),
                "subject": subject,
                "real_world": extra,
            }
            code = max(code, entry["exit_code"])
            entries.append(entry)
        if target != "all":
            _emit(_init_target_lines(entries[0]), entries[0], json_only)
            return code
        lines = [line for e in entries for line in _init_target_lines(e)]
        summary = {
            "command": "init-target",
            "mode": "real-world",
            "subject": subject,
            "out": str(out),
            "status": "needs_review" if code else "ok",
            "exit_code": code,
            "targets": entries,
        }
        _emit(lines, summary, json_only)
        return code

    _guard(run)


def _init_target_lines(entry: dict) -> list[str]:
    rw = entry["real_world"]
    lines = [f"[{rw['target']}] run directory: {entry['run_dir']}"]
    for key in ("compose_up", "doctor_cmd", "compose_down"):
        if rw[key]:
            lines.append(f"  {key}: {rw[key]}")
    if rw["post_boot_hook"]:
        lines.append(f"  post_boot_hook: {rw['post_boot_hook']['command']}")
    if rw["licence_notice"]:
        lines.append(f"  LICENCE: {rw['licence_notice']}")
    lines += [f"  REVIEW: {r}" for r in entry.get("needs_review") or []]
    return lines


@app.command("seal-target-profile")
def seal_target_profile_cmd(
    path: Path = typer.Argument(..., help="target-profile.json written by scaffold-mcp."),
    json_only: bool = JsonOpt,
) -> None:
    """Recompute both digests of an edited target profile, validate it, and write it back."""

    def run() -> int:
        try:
            done = target_files.seal_file(path)
        except target_files.TodoLeft as exc:
            raise NeedsInput(f"{exc}; replace every TODO, then seal again") from exc
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        _emit(
            [f"sealed {done['path']} ({done['tool_count']} tools)"],
            {"command": "seal-target-profile", "status": "ok", "exit_code": 0, **done},
            json_only,
        )
        return 0

    _guard(run)


class _OptionalFamilyCommand(TyperCommand):
    """Lets `--approve-family` stand alone (derive the family) or take a value."""

    def parse_args(self, ctx, args):
        args = list(args)
        out: list[str] = []
        for i, arg in enumerate(args):
            out.append(arg)
            if arg == "--approve-family" and (i + 1 == len(args) or args[i + 1].startswith("-")):
                out.append(profiles.DERIVE_FAMILY)
        return super().parse_args(ctx, out)


@app.command("discover-models")
def discover_models_cmd(
    profiles_file: Path | None = typer.Option(
        None, "--profiles-file", help="A profiles file to list, besides the default locations."
    ),
    approved_profiles: Path | None = typer.Option(None, "--approved-profiles"),
    probe_local: bool = typer.Option(
        False, "--probe-local", help="Ask Ollama (:11434) and vLLM (:8000) which models they serve."
    ),
    json_only: bool = JsonOpt,
) -> None:
    """List existing profiles and models already set up in your environment or harness."""

    def run() -> int:
        result = profiles.discover(
            profiles_file=profiles_file,
            approved_profiles=approved_profiles,
            probe_local=probe_local,
            env=os.environ,
            home=Path.home(),
        )
        _emit(profiles.discover_lines(result), result, json_only)
        return 0

    _guard(run)


@app.command("configure-profile", cls=_OptionalFamilyCommand)
def configure_profile_cmd(
    name: str = typer.Option(..., "--name"),
    base_url: str = typer.Option(..., "--base-url"),
    model: str = typer.Option(..., "--model"),
    api_key_env: str | None = typer.Option(
        None, "--api-key-env", help="Name of the environment variable that holds the key."
    ),
    no_api_key: bool = typer.Option(
        False, "--no-api-key", help="The endpoint needs no key (writes 'unused')."
    ),
    context_window: int | None = typer.Option(
        None,
        "--context-window",
        help="Model context window in tokens. Set it for pipeline profiles: without it the "
        "artifact generator assumes 32768 and drops scenarios (prompt_overflow, exported: 0).",
    ),
    max_completion_tokens: int | None = typer.Option(
        None,
        "--max-completion-tokens",
        help="Output token cap. Set it with --context-window for pipeline profiles.",
    ),
    profiles_file: Path = typer.Option(profiles.DEFAULT_PROFILES, "--profiles-file"),
    approve_family: str | None = typer.Option(
        None,
        "--approve-family",
        help="Add a family to approved-profiles.toml. Bare: the name up to its first '-'. "
        "Or --approve-family FAMILY.",
    ),
    approved_profiles: Path | None = typer.Option(None, "--approved-profiles"),
    overwrite: bool = typer.Option(False, "--overwrite"),
    json_only: bool = JsonOpt,
) -> None:
    """Write one model profile into a profiles file. The key is read from an environment
    variable and never printed."""

    def run() -> int:
        result = profiles.configure_profile(
            name=name,
            base_url=base_url,
            model=model,
            api_key_env=api_key_env,
            no_api_key=no_api_key,
            context_window=context_window,
            max_completion_tokens=max_completion_tokens,
            profiles_file=profiles_file,
            approve_family=approve_family,
            approved_profiles=approved_profiles,
            overwrite=overwrite,
            env=os.environ,
            home=Path.home(),
        )
        lines = [
            f"{k}: {v}"
            for k, v in result.items()
            if k not in ("command", "status", "exit_code", "warnings")
        ]
        lines += [f"WARNING: {w}" for w in result["warnings"]]
        _emit(lines, result, json_only)
        return 0

    _guard(run)


@app.command("export-env")
def export_env_cmd(
    profiles_file: Path = typer.Option(..., "--profiles-file"),
    profile: str = typer.Option(..., "--profile", help="Profile name (a top-level key)."),
    target: str = typer.Option(..., "--for", help="target (OPENAI_*, MODEL_ID) or map."),
) -> None:
    """Print `export` lines for a profile. Use: eval "$(asago-skill export-env ...)".

    The lines carry the key, so stdout is for `eval` only. Nothing is written to a summary.
    """
    try:
        lines = profiles.export_env_lines(profiles_file, profile, target)
    except InputError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(3) from exc
    typer.echo("\n".join(lines))


@app.command("setup")
def setup_cmd_cmd(
    tier: list[str] = typer.Option(
        [], "--tier", help="light (helpers), stack (pipeline), garak (Garak+MiMCP), host (gateway)."
    ),
    full: bool = typer.Option(False, "--full", help="stack, garak and host."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the steps and run nothing."),
    json_only: bool = JsonOpt,
) -> None:
    """Install the tiers with the exact pinned commands. Safe to re-run."""

    def run() -> int:
        tiers = list(setup_cmd.FULL) if full else tier
        if not tiers:
            raise InputError("pass --tier light|stack|garak|host (repeatable) or --full")
        for t in tiers:
            _choice(t, setup_cmd.TIERS, "tier")
        printed: list[str] = []
        summary = setup_cmd.run_setup(
            tiers,
            env=os.environ,
            home=Path.home(),
            dry_run=dry_run,
            emit=(lambda s: printed.append(s)) if json_only else typer.echo,
        )
        _emit([f"setup: {summary['status']}"], summary, json_only)
        return summary["exit_code"]

    _guard(run)


@app.command("scaffold-mcp")
def scaffold_mcp_cmd(
    url: str = typer.Option(
        ..., "--url", help="Streamable HTTP MCP endpoint, e.g. http://host:9101/mcp"
    ),
    out: Path = typer.Option(..., "--out", help="Directory for the drafts."),
    timeout: float = typer.Option(15.0, "--timeout"),
    json_only: bool = JsonOpt,
) -> None:
    """Draft tools-list.json, target-profile.json and runtime-contract.json from tools/list."""

    def run() -> int:
        summary = mcp_scaffold.scaffold(url, out, timeout)
        summary.update(status="needs_review", exit_code=2 if summary["needs_review"] else 0)
        lines = [f"{summary['tool_count']} tools listed from {url}"]
        lines += [f"wrote {f}" for f in summary["files"]]
        lines.append(
            f"{summary['todo_count']} TODO markers: a human must review the drafts before use"
        )
        lines.append("next: " + summary["next"])
        _emit(lines, summary, json_only)
        return summary["exit_code"]

    _guard(run)


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
