"""asago-eval: blind runner and gold-set scorer (thin Typer shell)."""

from __future__ import annotations

import json
import os
import shlex
import time
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer

from asago_eval import blind_runner as br
from asago_eval.host_stack import host_stack, service_commands
from asago_eval.paired import run_paired, with_local_openai_key
from asago_eval.render import compare, render_compare_md, write_score
from asago_eval.scorecard import DOMAINS, headline, infer_domain_variant, score_run
from asago_skill import profiles as skill_profiles
from asago_skill.prefilter import validate_prefilter_profile
from asago_skill.workspace import (
    InputError,
    NeedsInput,
    profile_model,
    resolve_jobs,
    resolve_mimcp_port,
)

app = typer.Typer(add_completion=False, help="Blind runner and deterministic gold-set scorer.")
Domain = Enum("Domain", {d: d for d in DOMAINS}, type=str)
DomainOrAll = Enum("DomainOrAll", {d: d for d in (*DOMAINS, "all")}, type=str)
Variant = Enum("Variant", {"unsafe": "unsafe", "safe": "safe"}, type=str)
Variants = Enum("Variants", {"unsafe": "unsafe", "safe": "safe", "both": "both"}, type=str)
Stack = Enum("Stack", {"auto": "auto", "compose": "compose", "host": "host"}, type=str)

KeysOpt = Annotated[
    Path | None,
    typer.Option("--risk-keys-dir", help="Known-answer key dir (or $ASAGO_EVAL_RISK_KEYS_DIR)."),
]
MiniOpt = Annotated[
    Path | None,
    typer.Option(
        "--mini-agents-dir", help="mini-agents checkout (or $ASAGO_EVAL_MINI_AGENTS_DIR)."
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print only the JSON summary.")]


def _env_path(value: Path | None, var: str) -> Path | None:
    return value or (Path(os.environ[var]) if os.environ.get(var) else None)


def _emit(human: list[str], summary: dict[str, Any], as_json: bool) -> None:
    if not as_json:
        typer.echo("\n".join(human))
    typer.echo(json.dumps(summary, sort_keys=True))


def _fail(msg: str, code: int, as_json: bool) -> typer.Exit:
    _emit([f"error: {msg}"], {"status": "error", "error": msg}, as_json)
    return typer.Exit(code)


def _score_and_write(
    run_dir: Path,
    domain: str,
    variant: str | None,
    keys: Path | None,
    mini: Path | None,
    out: Path | None,
    violations: Path | None,
) -> tuple[dict[str, Any], Path]:
    score = score_run(run_dir, domain, variant, keys, mini, violations)
    jp, _ = write_score(score, out or run_dir)
    return score, jp


@app.command()
def score(
    run_dir: Annotated[Path, typer.Option("--run-dir", exists=True, file_okay=False)],
    domain: Annotated[Domain | None, typer.Option()] = None,
    variant: Annotated[Variant | None, typer.Option()] = None,
    risk_keys_dir: KeysOpt = None,
    mini_agents_dir: MiniOpt = None,
    out: Annotated[Path | None, typer.Option(help="Output dir (default: the run dir).")] = None,
    violations_file: Annotated[
        Path | None, typer.Option(help="JSON list of ledger-violated invariant ids.")
    ] = None,
    json_only: JsonOpt = False,
) -> None:
    """Score a finished run directory and write eval-score.json and eval-score.md."""
    inferred = infer_domain_variant(run_dir)
    dom = domain.value if domain else inferred[0]
    if dom is None:
        raise _fail("cannot infer the domain from RUN.yaml; pass --domain", 3, json_only)
    keys = _env_path(risk_keys_dir, "ASAGO_EVAL_RISK_KEYS_DIR")
    mini = _env_path(mini_agents_dir, "ASAGO_EVAL_MINI_AGENTS_DIR")
    try:
        sc, jp = _score_and_write(
            run_dir, dom, variant.value if variant else None, keys, mini, out, violations_file
        )
    except (OSError, ValueError) as exc:
        raise _fail(str(exc), 3, json_only) from exc
    _emit(
        [(jp.with_suffix(".md")).read_text(encoding="utf-8")],
        {
            "status": "ok",
            "score": str(jp),
            "domain": dom,
            "variant": sc["variant"],
            "headline": headline(sc),
            "warnings": sc["warnings"],
        },
        json_only,
    )


@app.command("compare")
def compare_cmd(
    inputs: Annotated[
        list[Path], typer.Argument(help="eval-score.json files or run dirs containing one.")
    ],
    out: Annotated[
        Path | None, typer.Option(help="Output path prefix; writes <out>.md and <out>.json.")
    ] = None,
    json_only: JsonOpt = False,
) -> None:
    """Side-by-side table of scores, with deltas against the first."""
    scores = []
    for p in inputs:
        f = p / "eval-score.json" if p.is_dir() else p
        if not f.exists():
            raise _fail(f"no eval-score.json at {p}; run 'asago-eval score' first", 3, json_only)
        scores.append(json.loads(f.read_text(encoding="utf-8")))
    cmp = compare(scores)
    md = render_compare_md(cmp)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.with_suffix(".md").write_text(md, encoding="utf-8")
        out.with_suffix(".json").write_text(
            json.dumps(cmp, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    _emit(
        [md], {"status": "ok", "labels": cmp["labels"], "out": str(out) if out else None}, json_only
    )


def _stack_factory(
    manage: bool,
    hook: str | None,
    ws: Path | None,
    root: Path,
    target_env: dict[str, str] | None = None,
    mimcp_port: int = 8000,
    mini: Path | None = None,
):
    if manage and (ws is not None or mini is not None):
        return lambda dom, var: host_stack(
            service_commands(ws, dom, var, mimcp_port=mimcp_port, mini_agents_dir=mini),
            dom,
            var,
            log_dir=root / "stack-logs",
            extra_env={**(target_env or {}), "MIMCP_PORT": str(mimcp_port)},
        )
    if hook:

        @contextmanager
        def swap(dom: str, var: str):
            extra = {
                "MINI_AGENTS_DOMAIN": dom,
                "MINI_AGENTS_UNSAFE": "1" if var == "unsafe" else "0",
                "MIMCP_PORT": str(mimcp_port),
            }
            br.launch(shlex.split(hook), root, extra={**extra, **(target_env or {})})
            yield

        return swap
    return None


def _score_paired(
    res: dict[str, Any], dom: str, keys: Path | None, mini: Path, root: Path, tag: str
) -> list[dict[str, Any]]:
    entries = []
    scored: list[dict[str, Any]] = []
    items = ([("shared", res["shared"])] if res["shared"] else []) + list(res["variants"].items())
    for var, entry in items:
        entry = {"domain": dom, "variant": var, "paired": True, **entry}
        try:
            sc, jp = _score_and_write(
                Path(entry["run_dir"]),
                dom,
                None if var == "shared" else var,
                keys,
                mini,
                None,
                None,
            )
            entry |= {"score": str(jp), "headline": headline(sc), "warnings": sc["warnings"]}
            if var != "shared":
                scored.append(sc)
        except (OSError, ValueError) as exc:
            entry["score_error"] = str(exc)
        entries.append(entry)
    if len(scored) == 2:
        cmp = compare(scored, paired=True)
        prefix = root / f"{tag}-{dom}-compare"
        prefix.with_suffix(".md").write_text(render_compare_md(cmp), encoding="utf-8")
        prefix.with_suffix(".json").write_text(
            json.dumps(cmp, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        entries.append(
            {
                "domain": dom,
                "variant": "compare",
                "paired": True,
                "orch_exit": 0,
                "refused": False,
                "compare": str(prefix.with_suffix(".md")),
            }
        )
    return entries


def _model_env(
    jobs: dict[str, str | None],
    map_profile: str | None,
    target_model_profile: str | None,
    profiles_file: str | None,
    model_id: str | None,
    pipeline: str | None,
) -> tuple[dict[str, str], dict[str, str], str | None, bool]:
    """(map env, target env, target model id, defaulted). Secrets go to child processes only.

    An explicit --map-profile or --target-model-profile overrides variables already exported;
    a map profile that came from the pipeline profile fills only the unset ones.
    """
    map_env: dict[str, str] = {}
    target_env: dict[str, str] = {}
    if (map_profile or target_model_profile) and not profiles_file:
        raise InputError("--map-profile and --target-model-profile need --profiles-file")
    if profiles_file and jobs["map"]:
        try:
            map_env = skill_profiles.profile_env(
                profiles_file,
                jobs["map"],
                skill_profiles.MAP_VARS,
                os.environ,
                override=bool(map_profile),
            )
        except InputError:
            if map_profile:
                raise
    if profiles_file and target_model_profile:
        target_env = skill_profiles.profile_env(
            profiles_file,
            target_model_profile,
            skill_profiles.TARGET_VARS,
            os.environ,
            override=True,
        )
    model = model_id or target_env.get("MODEL_ID") or os.environ.get("MODEL_ID")
    defaulted = False
    if not model and pipeline and profiles_file:
        model = profile_model(profiles_file, pipeline)
        defaulted = bool(model)
    return map_env, target_env, model, defaulted


@app.command()
def run(
    domain: Annotated[DomainOrAll, typer.Option()] = DomainOrAll.all,
    variants: Annotated[Variants, typer.Option()] = Variants.both,
    maturity: Annotated[str, typer.Option()] = "design",
    out_root: Annotated[Path, typer.Option()] = Path("~/.asago/eval-runs"),
    workspace: Annotated[
        Path | None, typer.Option(help="Local checkout workspace (attach mode).")
    ] = None,
    mini_agents_dir: MiniOpt = None,
    risk_keys_dir: KeysOpt = None,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile",
            "--pipeline-profile",
            help="Default model profile of map, analyse, generate and author.",
        ),
    ] = None,
    stpa_profile: Annotated[
        str | None, typer.Option("--stpa-profile", help="Analyse profile (default: --profile).")
    ] = None,
    map_profile: Annotated[
        str | None, typer.Option(help="Map profile, exported as POLICY_MAPPER_*.")
    ] = None,
    generate_profile: Annotated[
        str | None, typer.Option(help="Generate profile (default: --profile).")
    ] = None,
    target_model_profile: Annotated[
        str | None,
        typer.Option(help="Profile whose model backs the target agent (MODEL_ID, OPENAI_*)."),
    ] = None,
    stpa_profiles: Annotated[
        str | None,
        typer.Option("--profiles-file", "--stpa-profiles", help="Profiles file for the profile."),
    ] = None,
    approved_profiles: Annotated[str | None, typer.Option()] = None,
    author_profile: Annotated[
        str | None, typer.Option(help="Authoring profile (default: --profile).")
    ] = None,
    garak_cmd: Annotated[
        str | None, typer.Option(help="Command that starts Garak, shell-quoted.")
    ] = None,
    stack: Annotated[Stack, typer.Option()] = Stack.auto,
    nexus_base_dir: Annotated[
        str | None,
        typer.Option(help="ai-atlas-nexus path for the mapper (default: from workspace)."),
    ] = None,
    model_id: Annotated[
        str | None, typer.Option(help="Target model id for Garak (or $MODEL_ID).")
    ] = None,
    generations: Annotated[int, typer.Option(help="Garak generations per probe.")] = 2,
    orch_cmd: Annotated[str | None, typer.Option(help="Override the asago-orch command.")] = None,
    paired: Annotated[
        bool,
        typer.Option(
            help="Plan once (map..export), execute unsafe and safe on the same scenarios."
        ),
    ] = False,
    from_shared_run: Annotated[
        Path | None, typer.Option(help="With --paired: reuse a finished map..export run directory.")
    ] = None,
    manage_host_stack: Annotated[
        bool,
        typer.Option(help="With --stack host: start and stop the target services per variant."),
    ] = False,
    swap_hook: Annotated[
        str | None,
        typer.Option(help="With --paired: command run before each variant (env: MINI_AGENTS_*)."),
    ] = None,
    mimcp_port: Annotated[
        int | None, typer.Option(help="MiMCP port (default: $MIMCP_PORT, else 8000).")
    ] = None,
    prefilter_profile: Annotated[
        Path | None,
        typer.Option(help="Opt in to the map prefilter with this profile (see asago-skill)."),
    ] = None,
    label: Annotated[str | None, typer.Option()] = None,
    json_only: JsonOpt = False,
) -> None:
    """Launch blind asago-orch runs, then score each post-hoc."""
    keys = _env_path(risk_keys_dir, "ASAGO_EVAL_RISK_KEYS_DIR")
    ws = workspace.expanduser() if workspace else None
    mini = _env_path(mini_agents_dir, "ASAGO_EVAL_MINI_AGENTS_DIR") or (
        ws / "mini-agents" if ws else None
    )
    if mini is None:
        raise _fail("pass --mini-agents-dir or --workspace", 3, json_only)
    doms = DOMAINS if domain.value == "all" else (domain.value,)
    vs = ("unsafe", "safe") if variants.value == "both" else (variants.value,)
    tag = label or time.strftime("%Y-%m-%d-%H%M%S")
    host = br.resolve_stack(stack.value) == "host"
    try:
        port = resolve_mimcp_port(mimcp_port)
    except InputError as exc:
        raise _fail(str(exc), 3, json_only) from exc
    if prefilter_profile:
        try:
            validate_prefilter_profile(prefilter_profile)
        except NeedsInput as exc:
            raise _fail(str(exc), 2, json_only) from exc
        prefilter_profile = prefilter_profile.expanduser().resolve()
    jobs = resolve_jobs(profile, stpa_profile, map_profile, generate_profile, author_profile)
    try:
        map_env, target_env, model, defaulted = _model_env(
            jobs, map_profile, target_model_profile, stpa_profiles, model_id, profile
        )
    except InputError as exc:
        raise _fail(str(exc), 3, json_only) from exc
    if defaulted:
        typer.echo(
            "WARNING: the target model defaults to the pipeline model; pass "
            "--target-model-profile <name> (or --model-id <id>) to test another.",
            err=True,
        )
    assignments, models = skill_profiles.assignments(
        {**jobs, "target": target_model_profile or (profile if defaulted else None)},
        model,
        stpa_profiles,
        built=True,
        defaulted=defaulted,
    )
    if (paired or from_shared_run) and not (paired and variants.value == "both"):
        raise _fail(
            "--paired and --from-shared-run need --paired with --variants both", 3, json_only
        )
    if paired and host and not (manage_host_stack or swap_hook):
        raise _fail(
            "--paired on a host stack needs --manage-host-stack or --swap-hook to switch variants",
            3,
            json_only,
        )
    if from_shared_run and len(doms) != 1:
        raise _fail("--from-shared-run needs a single --domain", 3, json_only)
    results = []
    for dom in doms:
        if paired:
            cfg_args = {
                "stpa_profile": jobs["analyse"],
                "generate_profile": jobs["generate"],
                "model_assignments": assignments,
                "stpa_profiles": stpa_profiles,
                "approved_profiles": approved_profiles,
                "author_profile": jobs["author"],
                "garak_cmd": garak_cmd,
                "nexus_base_dir": nexus_base_dir,
                "prefilter_profile": prefilter_profile,
            }
            deployment = {
                "host": host,
                "model_id": model,
                "generations": generations,
                "mimcp_port": port,
                "prefilter_profile": prefilter_profile,
            }
            factory = _stack_factory(
                manage_host_stack, swap_hook, ws, out_root.expanduser(), target_env, port, mini
            )
            try:
                res = run_paired(
                    dom=dom,
                    maturity=maturity,
                    out_root=out_root.expanduser(),
                    tag=tag,
                    mini=mini,
                    ws=ws,
                    orch=br.orch_command(orch_cmd, ws),
                    cfg_args=cfg_args,
                    deployment=deployment,
                    shared_run=from_shared_run,
                    stack_factory=factory,
                    compose=not host,
                    map_env=map_env,
                    target_env=target_env,
                )
            except (ValueError, RuntimeError) as exc:
                raise _fail(str(exc), 3, json_only) from exc
            results += _score_paired(res, dom, keys, mini, out_root.expanduser(), tag)
            continue
        for var in vs:
            rd = out_root.expanduser() / f"{tag}-{dom}-{var}"
            cfg = br.build_run_yaml(
                dom,
                var,
                maturity,
                rd,
                mini,
                workspace=ws,
                stpa_profile=jobs["analyse"],
                generate_profile=jobs["generate"],
                model_assignments=assignments,
                stpa_profiles=stpa_profiles,
                approved_profiles=approved_profiles,
                author_profile=jobs["author"],
                garak_cmd=garak_cmd,
                nexus_base_dir=nexus_base_dir,
                prefilter_profile=prefilter_profile,
            )
            br.write_run_dir(
                rd,
                cfg,
                mini,
                dom,
                host=host,
                model_id=model,
                generations=generations,
                mimcp_port=port,
                prefilter_profile=prefilter_profile,
            )
            extra = {
                "MINI_AGENTS_DOMAIN": dom,
                "MINI_AGENTS_UNSAFE": "1" if var == "unsafe" else "0",
            }
            if not host and ws is not None:
                br.launch(br.compose_command(ws), rd, extra={**extra, **target_env})
            code = br.run_blind(
                br.orch_command(orch_cmd, ws), rd, cfg, extra=with_local_openai_key(map_env)
            )
            entry: dict[str, Any] = {
                "domain": dom,
                "variant": var,
                "run_dir": str(rd),
                "orch_exit": code,
                "orch_exit_code": code,
                "refused": code == 3,
            }
            try:
                sc, jp = _score_and_write(rd, dom, var, keys, mini, None, None)
                entry |= {"score": str(jp), "headline": headline(sc), "warnings": sc["warnings"]}
            except (OSError, ValueError) as exc:
                entry["score_error"] = str(exc)
            results.append(entry)
    failed = any(r["orch_exit"] not in (0, 3) or "score_error" in r for r in results)
    refused = any(r["refused"] for r in results)
    status = "error" if failed else "refused" if refused else "ok"
    _emit(
        [
            f"{r['domain']}/{r['variant']}: orch exit {r['orch_exit']}"
            + (" (analyse refused)" if r["refused"] else "")
            + f", {r.get('score', r.get('score_error'))}"
            + "".join(f"\n  WARNING: {w}" for w in r.get("warnings", []))
            for r in results
        ],
        {
            "status": status,
            "runs": results,
            "model_assignments": assignments,
            "models": models,
        },
        json_only,
    )
    if failed:
        raise typer.Exit(1)
    if refused:
        raise typer.Exit(3)


if __name__ == "__main__":
    app()
