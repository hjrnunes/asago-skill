"""asago-skill: plan, doctor, init-demo, init-custom, scaffold-mcp.

Every command prints readable text, then one JSON summary on the last stdout line
(--json prints only that line). Exit codes: 0 done, 2 needs your review or input,
3 blocked by a preflight or input problem, 1 unexpected failure.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import typer

from . import doctor as doctor_mod
from . import init as init_mod
from . import mcp_scaffold, plan
from .workspace import (
    DEFAULT_GENERATIONS,
    InputError,
    ModelArgs,
    NeedsInput,
    repo_root,
    resolve_toolchain,
)

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)

JsonOpt = typer.Option(False, "--json", help="Print only the JSON summary.")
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
    mode: str = typer.Option(..., "--mode", help="demo or custom"),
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
    mode: str = typer.Option("custom", "--mode", help="demo or custom"),
    stack: str = typer.Option("auto", "--stack", help="auto, compose or host"),
    mini_agents_dir: Path | None = typer.Option(None, "--mini-agents-dir"),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd", help="e.g. 'python -m garak'"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    approved_profiles: str | None = typer.Option(None, "--approved-profiles"),
    profiles_file: str | None = typer.Option(None, "--profiles-file"),
    stpa_profile: str | None = typer.Option(None, "--stpa-profile"),
    profile: str | None = typer.Option(None, "--profile", help="Same as --stpa-profile."),
    run_yaml: Path | None = typer.Option(
        None, "--run-yaml", help="Read commands and analyse profile args from a RUN.yaml."
    ),
    check_ports: bool = typer.Option(False, "--check-ports", help="Probe :9321, :8000 and :9101."),
    json_only: bool = JsonOpt,
) -> None:
    """Check tools, Garak plugins, the stack, env var names and approved profiles."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        _choice(mode, plan.MODES, "mode")
        _choice(stack, ("auto", "compose", "host"), "stack")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
        profile_name = stpa_profile or profile
        profiles = profiles_file
        approved = approved_profiles
        if run_yaml:
            settings = doctor_mod.run_yaml_settings(run_yaml)
            for key, value in settings["commands"].items():
                if key in chain.commands and not (key == "garak" and garak_cmd):
                    chain.commands[key] = value
            profile_name = profile_name or settings["stpa_profile"]
            profiles = profiles or settings["profiles_file"]
            approved = approved or settings["approved_profiles"]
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
            check_ports=check_ports,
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


def _model(
    stpa_profile,
    stpa_profiles,
    approved_profiles,
    author_profile,
    profiles_file,
    max_workers,
    profile=None,
) -> ModelArgs:
    return ModelArgs(
        stpa_profile,
        stpa_profiles,
        approved_profiles,
        author_profile,
        profiles_file,
        max_workers,
        profile,
    )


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
        help="Shortcut: sets --stpa-profile and --author-profile; fills --model-id from the "
        "profile's model in --profiles-file.",
    ),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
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
            model=_model(
                stpa_profile,
                stpa_profiles,
                approved_profiles,
                author_profile,
                profiles_file,
                max_workers,
                profile,
            ),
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
        help="Shortcut: sets --stpa-profile and --author-profile; fills --model-id from the "
        "profile's model in --profiles-file.",
    ),
    garak_cmd: str | None = typer.Option(None, "--garak-cmd"),
    garak_pythonpath: str | None = typer.Option(None, "--garak-pythonpath"),
    json_only: bool = JsonOpt,
) -> None:
    """Snapshot your own inputs (with SHA-256) into a fresh run directory and write RUN.yaml."""

    def run() -> int:
        _choice(subject, plan.SUBJECTS, "subject")
        chain = resolve_toolchain(workspace, garak_cmd, garak_pythonpath)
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
            target_name=target_name,
            label=label,
            out_dir=out_dir,
            generations=generations,
            model_id=model_id,
            model=_model(
                stpa_profile,
                stpa_profiles,
                approved_profiles,
                author_profile,
                profiles_file,
                max_workers,
                profile,
            ),
        )
        return _finish("init-custom", result, json_only, {"subject": subject})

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
        _emit(lines, summary, json_only)
        return summary["exit_code"]

    _guard(run)


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
