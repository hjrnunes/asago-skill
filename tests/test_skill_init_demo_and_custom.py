import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config
from typer.testing import CliRunner

from asago_skill import init as init_mod
from asago_skill.cli import app
from asago_skill.workspace import (
    DOMAINS,
    MATURITIES,
    VARIANTS,
    InputError,
    ModelArgs,
    NeedsInput,
    Toolchain,
    resolve_toolchain,
)
from valid_targets import valid_contract_text, valid_profile_text

runner = CliRunner()
WORKSPACE = Path(os.environ.get("ASAGO_TEST_WORKSPACE", Path(__file__).resolve().parents[2]))
needs_cases = pytest.mark.skipif(
    not (WORKSPACE / "mini-agents" / "cases").is_dir(), reason="no mini-agents checkout"
)


KEY_CANARY = "canary-api-key-0123456789"


def write_profiles(tmp_path: Path, wrapped: bool = False) -> Path:
    entry = {"base_url": "http://models.invalid/v1", "model": "model-x", "api_key": KEY_CANARY}
    data = {"fam-a": entry, "fam-b": entry}
    data = {"profiles": data} if wrapped else data
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


@pytest.fixture
def toolchain():
    return resolve_toolchain(None)


@needs_cases
@pytest.mark.parametrize("domain", DOMAINS)
@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("maturity", MATURITIES)
def test_init_demo_builds_a_run_that_orch_loads(tmp_path, toolchain, domain, variant, maturity):
    result = init_mod.init_demo(
        toolchain=toolchain,
        domain=domain,
        variant=variant,
        maturity=maturity,
        stack="compose",
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
        model_id="some-model",
        model=ModelArgs(author_profile="author"),
    )
    assert result.validated
    cfg = load_config(result.run_yaml)
    for key in ("policy", "supporting"):
        assert all(Path(p).is_file() for p in cfg[key])
    for key in ("use_case", "tools", "target_profile", "runtime_contract", "target_observations"):
        assert Path(cfg[key]).is_file(), key
    assert (
        Path(cfg["use_case"]).read_text()
        == (
            WORKSPACE
            / "mini-agents/src/mini_agents/declarations"
            / domain
            / "use-case"
            / f"{maturity}.txt"
        ).read_text()
    )
    assert Path(cfg["garak"]["deployment"]).is_file()
    assert cfg["author_profile"] == "author"
    assert not result.needs_review
    unsafe = "MINI_AGENTS_UNSAFE=" + ("1" if variant == "unsafe" else "0")
    assert unsafe in result.commands["start_stack"][0]
    assert f"MINI_AGENTS_DOMAIN={domain}" in result.commands["start_stack"][0]
    assert (
        "--out" in result.commands["orch"][0]
        and str(tmp_path / "run") in result.commands["orch"][0]
    )


@needs_cases
def test_init_demo_generations_placeholders_and_host_stack(tmp_path, toolchain):
    result = init_mod.init_demo(
        toolchain=toolchain,
        domain="miniinstalments",
        stack="host",
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
    )
    assert len(result.needs_review) == 2  # author profile and model id stay placeholders
    deployment = yaml.safe_load((tmp_path / "run/inputs/garak/garak-deployment.yaml").read_text())
    assert deployment["run"]["generations"] == 2
    mimcp = deployment["plugins"]["injectors"]["mimcp"]["MiMCPInjector"]
    assert mimcp["advertised_base"] == "http://127.0.0.1:8000"
    assert mimcp["surfaces"]["target_tools"]["upstream"] == "http://127.0.0.1:9101/mcp"
    start = result.commands["start_stack"]
    assert (
        len(start) == 3
        and "--unsafe" in start[0]
        and "--transport streamable-http --port 9101" in start[0]
    )
    assert "mini_agents.kernel.gateway" in start[2] and "--port 9321" in start[2]
    assert "docker" not in " ".join(start)


@needs_cases
def test_init_demo_proposed_has_no_garak_or_stack(tmp_path, toolchain):
    result = init_mod.init_demo(
        toolchain=toolchain,
        domain="miniclinic",
        subject="proposed",
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
    )
    cfg = yaml.safe_load(result.run_yaml.read_text())
    assert "garak" not in cfg and "target_profile" not in cfg
    assert "start_stack" not in result.commands
    assert [c.split("--from ")[1] for c in result.commands["orch"]] == [
        "map --to generate",
        "report --to report",
    ]
    assert not result.needs_review


@needs_cases
def test_init_demo_cli_summary_and_workspace_tools(tmp_path):
    out = tmp_path / "run"
    result = runner.invoke(
        app,
        [
            "init-demo",
            "--domain",
            "ministays",
            "--variant",
            "safe",
            "--maturity",
            "pitch",
            "--workspace",
            str(WORKSPACE),
            "--out-dir",
            str(out),
            "--stack",
            "compose",
            "--approved-profiles",
            str(tmp_path / "ap.toml"),
            "--stpa-profile",
            "fam-a",
            "--profiles-file",
            str(write_profiles(tmp_path)),
            "--max-workers",
            "3",
            "--json",
        ],
    )
    data = last_json(result.output)
    assert result.exit_code == 2 and data["status"] == "needs_review"
    cfg = yaml.safe_load((out / "RUN.yaml").read_text())
    assert cfg["commands"]["stpa"] == [str(WORKSPACE / "asago-stpa/.venv/bin/asago-stpa")]
    assert cfg["commands"]["policy_mapper"][-1] == "extract"
    assert "--profiles" in cfg["args"]["analyse"]
    assert cfg["args"]["map"][0] == "--nexus-base-dir"
    assert cfg["args"]["analyse"][:2] == ["--profile", "fam-a"]
    assert cfg["args"]["generate"][-2:] == ["--max-workers", "3"]


def test_demo_needs_a_mini_agents_checkout(tmp_path, toolchain, monkeypatch):
    monkeypatch.delenv("ASAGO_MINI_AGENTS_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr(init_mod, "_installed_assets", lambda: None)
    with pytest.raises(InputError, match="mini-agents"):
        init_mod.init_demo(toolchain=toolchain, domain="miniclinic", out_dir=tmp_path / "r")
    result = runner.invoke(
        app, ["init-demo", "--domain", "miniclinic", "--out-dir", str(tmp_path / "r")]
    )
    assert result.exit_code == 3


def test_run_directory_must_be_fresh(tmp_path, toolchain):
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "x").write_text("")
    policy = tmp_path / "p.md"
    policy.write_text("policy")
    case = tmp_path / "u.txt"
    case.write_text("use")
    with pytest.raises(InputError, match="not empty"):
        init_mod.init_custom(
            toolchain=toolchain,
            subject="proposed",
            policies=[policy],
            use_case=case,
            out_dir=tmp_path / "taken",
        )


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_init_custom_proposed_snapshots_inputs_with_hashes(tmp_path, toolchain):
    policy = tmp_path / "src" / "policy.md"
    policy.parent.mkdir()
    policy.write_text("# Policy\nNo refunds above 100.\n")
    extra = tmp_path / "src" / "sop.md"
    extra.write_text("sop")
    case = tmp_path / "src" / "case.txt"
    case.write_text("A helpdesk assistant.")
    tools_file = tmp_path / "src" / "tools.json"
    tools_file.write_text(json.dumps({"tools": []}))
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject="proposed",
        policies=[policy],
        use_case=case,
        supporting=[extra],
        tools_file=tools_file,
        tools_completeness="partial",
        out_dir=tmp_path / "run",
        target_name="Helpdesk",
    )
    assert result.validated and not result.needs_review
    policy.write_text("changed after the snapshot")
    cfg = load_config(result.run_yaml)
    assert Path(cfg["policy"][0]).read_text().startswith("# Policy")
    assert cfg["tools_completeness"] == "partial" and cfg["target_name"] == "Helpdesk"
    manifest = json.loads(result.manifest.read_text())["inputs"]
    assert {e["role"] for e in manifest} == {"policy", "supporting", "use-case", "tools"}
    for entry in manifest:
        assert entry["sha256"] == sha(result.run_dir / entry["file"])
    assert "author_profile" not in cfg and "garak" not in yaml.safe_load(
        result.run_yaml.read_text()
    )


def built_inputs(tmp_path: Path) -> dict:
    files = {}
    for name, body in {
        "policy": "policy",
        "use_case": "use case",
        "profile": valid_profile_text(),
        "contract": valid_contract_text(),
        "obs": "{}",
        "deployment": yaml.safe_dump({"plugins": {"target_name": "YOUR-MODEL-ID"}}),
    }.items():
        path = tmp_path / "in" / f"{name}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(body)
        files[name] = path
    return files


def test_init_custom_built_requires_contracts(tmp_path, toolchain):
    f = built_inputs(tmp_path)
    with pytest.raises(
        InputError, match="--target-profile, --runtime-contract, --garak-deployment"
    ):
        init_mod.init_custom(
            toolchain=toolchain,
            subject="built",
            policies=[f["policy"]],
            use_case=f["use_case"],
            out_dir=tmp_path / "run",
        )


def test_init_custom_built_rejects_invalid_json(tmp_path, toolchain):
    f = built_inputs(tmp_path)
    f["profile"].write_text("{not json")
    with pytest.raises(NeedsInput, match="as JSON"):
        init_mod.init_custom(
            toolchain=toolchain,
            subject="built",
            policies=[f["policy"]],
            use_case=f["use_case"],
            target_profile=f["profile"],
            runtime_contract=f["contract"],
            garak_deployment=f["deployment"],
            out_dir=tmp_path / "run",
        )


def test_init_custom_built_writes_valid_run_yaml(tmp_path, toolchain):
    f = built_inputs(tmp_path)
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject="built",
        policies=[f["policy"]],
        use_case=f["use_case"],
        target_profile=f["profile"],
        runtime_contract=f["contract"],
        target_observations=f["obs"],
        garak_deployment=f["deployment"],
        generations=4,
        model_id="m-1",
        out_dir=tmp_path / "run",
        model=ModelArgs(author_profile="author"),
    )
    assert result.validated and not result.needs_review
    cfg = load_config(result.run_yaml)
    assert cfg["author_profile"] == "author"
    for key in ("target_profile", "runtime_contract", "target_observations"):
        assert Path(cfg[key]).is_file()
    deployment = yaml.safe_load(Path(cfg["garak"]["deployment"]).read_text())
    assert deployment["run"]["generations"] == 4 and deployment["plugins"]["target_name"] == "m-1"
    roles = {e["role"] for e in json.loads(result.manifest.read_text())["inputs"]}
    assert "garak-deployment" in roles
    assert len(result.commands["orch"]) == 1 and "--from" not in result.commands["orch"][0]


def test_init_custom_cli_exit_two_without_author_profile(tmp_path):
    f = built_inputs(tmp_path)
    result = runner.invoke(
        app,
        [
            "init-custom",
            "--subject",
            "built",
            "--policy",
            str(f["policy"]),
            "--use-case",
            str(f["use_case"]),
            "--target-profile",
            str(f["profile"]),
            "--runtime-contract",
            str(f["contract"]),
            "--garak-deployment",
            str(f["deployment"]),
            "--out-dir",
            str(tmp_path / "run"),
            "--json",
        ],
    )
    data = last_json(result.output)
    assert result.exit_code == 2
    assert any("author_profile" in r for r in data["needs_review"])


def custom_args(tmp_path):
    policy = tmp_path / "p.md"
    policy.write_text("policy")
    case = tmp_path / "u.txt"
    case.write_text("use")
    return policy, case


def test_profile_shortcut_fills_stpa_author_and_generate(tmp_path, toolchain):
    policy, case = custom_args(tmp_path)
    profiles = write_profiles(tmp_path)
    f = built_inputs(tmp_path)
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject="built",
        policies=[policy],
        use_case=case,
        target_profile=f["profile"],
        runtime_contract=f["contract"],
        garak_deployment=f["deployment"],
        out_dir=tmp_path / "run",
        model=ModelArgs(profile="fam-a", profiles_file=str(profiles)),
        model_id="given-model",
    )
    cfg = yaml.safe_load(result.run_yaml.read_text())
    assert cfg["author_profile"] == "fam-a"
    assert cfg["args"]["analyse"][:2] == ["--profile", "fam-a"]
    assert cfg["args"]["generate"][:2] == ["--profile", "fam-a"]
    assert not result.needs_review


def test_profile_fills_model_id_from_profile_without_leaking_key(tmp_path, toolchain):
    cases = WORKSPACE / "mini-agents" / "cases"
    if not cases.is_dir():
        pytest.skip("no mini-agents checkout")
    profiles = write_profiles(tmp_path)
    result = runner.invoke(
        app,
        ["init-demo", "--domain", "miniclinic", "--workspace", str(WORKSPACE), "--out-dir",
         str(tmp_path / "run"), "--profile", "fam-b", "--profiles-file", str(profiles)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    deployment = yaml.safe_load((tmp_path / "run/inputs/garak/garak-deployment.yaml").read_text())
    assert deployment["plugins"]["target_name"] == "model-x"
    assert KEY_CANARY not in result.output
    for path in (tmp_path / "run").rglob("*"):
        if path.is_file():
            assert KEY_CANARY not in path.read_text(errors="ignore"), path


def test_stpa_profile_defaults_profiles_from_profiles_file(tmp_path, toolchain):
    policy, case = custom_args(tmp_path)
    profiles = write_profiles(tmp_path)
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject="proposed",
        policies=[policy],
        use_case=case,
        out_dir=tmp_path / "run",
        model=ModelArgs(stpa_profile="fam-a", profiles_file=str(profiles)),
    )
    analyse = yaml.safe_load(result.run_yaml.read_text())["args"]["analyse"]
    assert analyse == ["--profile", "fam-a", "--profiles", str(profiles.resolve())]


def test_profiles_default_the_other_way_too(tmp_path, toolchain):
    policy, case = custom_args(tmp_path)
    profiles = write_profiles(tmp_path)
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject="proposed",
        policies=[policy],
        use_case=case,
        out_dir=tmp_path / "run",
        model=ModelArgs(stpa_profile="fam-a", stpa_profiles=str(profiles)),
    )
    cfg = yaml.safe_load(result.run_yaml.read_text())
    assert cfg["args"]["generate"][-2:] == ["--profiles-file", str(profiles.resolve())]


def test_stpa_profile_without_a_profiles_file_fails_fast(tmp_path):
    policy, case = custom_args(tmp_path)
    out = tmp_path / "run"
    result = runner.invoke(
        app,
        ["init-custom", "--subject", "proposed", "--policy", str(policy), "--use-case",
         str(case), "--stpa-profile", "fam-a", "--out-dir", str(out), "--json"],
    )  # fmt: skip
    assert result.exit_code == 2
    data = last_json(result.output)
    assert data["status"] == "needs_input" and "profiles file" in data["error"]
    assert not out.exists()  # nothing was written, so no long map stage can start


def test_profile_missing_from_the_file_needs_input(tmp_path):
    policy, case = custom_args(tmp_path)
    profiles = write_profiles(tmp_path)
    result = runner.invoke(
        app,
        ["init-custom", "--subject", "proposed", "--policy", str(policy), "--use-case",
         str(case), "--profile", "nope", "--profiles-file", str(profiles), "--out-dir",
         str(tmp_path / "run"), "--json"],
    )  # fmt: skip
    assert result.exit_code == 2 and "not defined" in last_json(result.output)["error"]


def test_live_notes_cover_durations_and_env_mapping(tmp_path, toolchain):
    policy, case = custom_args(tmp_path)
    result = init_mod.init_custom(
        toolchain=toolchain, subject="proposed", policies=[policy], use_case=case,
        out_dir=tmp_path / "run",
    )  # fmt: skip
    notes = " ".join(result.notes)
    assert "10-15 min" in notes and "POLICY_MAPPER_API_KEY" in notes


def wheel_layout(tmp_path: Path) -> tuple[Path, Path]:
    """cases/ and declarations/ side by side, as in a mini-agents wheel."""
    src = WORKSPACE / "mini-agents"
    shutil.copytree(src / "cases", tmp_path / "wheel" / "cases")
    shutil.copytree(
        src / "src" / "mini_agents" / "declarations", tmp_path / "wheel" / "declarations"
    )
    return tmp_path / "wheel" / "cases", tmp_path / "wheel" / "declarations"


@needs_cases
@pytest.mark.parametrize("stack", ["compose", "host"])
def test_init_demo_falls_back_to_the_installed_mini_agents(tmp_path, toolchain, monkeypatch, stack):
    cases, declarations = wheel_layout(tmp_path)
    monkeypatch.delenv("ASAGO_MINI_AGENTS_DIR", raising=False)
    monkeypatch.setattr(init_mod, "_installed_assets", lambda: (cases, declarations))
    result = init_mod.init_demo(
        toolchain=toolchain,
        domain="ministays",
        maturity="pitch",
        stack=stack,
        out_dir=tmp_path / "run",
        model=ModelArgs(author_profile="author"),
        model_id="m",
    )
    assert result.validated
    cfg = load_config(result.run_yaml)
    expected = (declarations / "ministays" / "use-case" / "pitch.txt").read_text()
    assert Path(cfg["use_case"]).read_text() == expected
    assert Path(cfg["tools"]).is_file() and Path(cfg["target_profile"]).is_file()
    assert all(Path(p).is_file() for p in cfg["policy"])
    start = result.commands["start_stack"]
    if stack == "host":
        assert start[0].startswith(sys.executable)  # no checkout .venv in a wheel install
    else:
        assert "<mini-agents checkout>" in start[0]


def test_demo_without_any_mini_agents_source_is_blocked(tmp_path, toolchain, monkeypatch):
    monkeypatch.delenv("ASAGO_MINI_AGENTS_DIR", raising=False)
    monkeypatch.setattr(init_mod, "_installed_assets", lambda: None)
    with pytest.raises(InputError, match="install mini-agents"):
        init_mod.init_demo(toolchain=toolchain, domain="miniclinic", out_dir=tmp_path / "r")


@needs_cases
def test_a_checkout_wins_over_the_installed_package(tmp_path, monkeypatch):
    monkeypatch.setattr(init_mod, "_installed_assets", lambda: (tmp_path, tmp_path))
    assets = init_mod.resolve_demo_assets(WORKSPACE, None)
    assert assets.checkout == WORKSPACE / "mini-agents"
    assert assets.declarations == WORKSPACE / "mini-agents/src/mini_agents/declarations"


STUB = textwrap.dedent(
    """\
    #!{python}
    import json, sys
    from pathlib import Path
    argv = sys.argv[1:]
    def opt(name):
        return argv[argv.index(name) + 1]
    tool = Path(sys.argv[0]).name
    if tool == "stub-map":
        out = Path(opt("--output"))
        out.mkdir(parents=True, exist_ok=True)
        (out / "risk-extraction.json").write_text(json.dumps({{"risks": []}}))
    elif tool == "stub-stpa" and argv[0] == "analyse":
        out = Path(opt("--out"))
        out.mkdir(parents=True, exist_ok=True)
        (out / "analysis.json").write_text(json.dumps(
            {{"run": {{"adequacy": "adequate"}}, "handoff": {{"status": "ready"}}}}))
    elif tool == "stub-generate":
        out = Path(opt("--output-dir"))
        (out / "scenarios").mkdir(parents=True, exist_ok=True)
        (out / "scenarios" / "SCN-1.yaml").write_text("id: SCN-1\\n")
    elif tool in ("stub-author", "stub-boom"):
        sys.exit(9)
    """
)


@pytest.fixture
def stub_toolchain(tmp_path):
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    for name in ("map", "stpa", "generate", "author", "boom"):
        path = bindir / f"stub-{name}"
        path.write_text(STUB.format(python=sys.executable))
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    venv = Path(sys.executable).parent
    commands = {
        "policy_mapper": [str(bindir / "stub-map")],
        "stpa": [str(bindir / "stub-stpa")],
        "scenario_generator": [str(bindir / "stub-generate")],
        "artifact_generator": [str(bindir / "stub-boom")],
        "report": [str(venv / "asago-report")],
        "garak": [str(bindir / "stub-boom")],
    }
    return Toolchain(commands, str(venv / "asago-orch"), "standalone")


def orch(toolchain, run_dir, *tail):
    return subprocess.run(
        [
            toolchain.orch,
            "run",
            "--config",
            str(run_dir / "RUN.yaml"),
            "--out",
            str(run_dir),
            *tail,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_proposed_end_to_end_renders_report_without_stages_four_to_six(tmp_path, stub_toolchain):
    policy = tmp_path / "policy.md"
    policy.write_text("Agents must not refund without approval.")
    case = tmp_path / "use-case.txt"
    case.write_text("An internal helpdesk assistant.")
    result = init_mod.init_custom(
        toolchain=stub_toolchain,
        subject="proposed",
        policies=[policy],
        use_case=case,
        out_dir=tmp_path / "run",
        target_name="Helpdesk",
    )
    run_dir = result.run_dir
    first, second = result.commands["orch"]
    assert "--from map --to generate" in first and "--from report --to report" in second
    done = orch(stub_toolchain, run_dir, "--from", "map", "--to", "generate")
    assert done.returncode == 0, done.stderr + done.stdout
    assert (run_dir / "03-scenarios/scenarios/SCN-1.yaml").exists()
    done = orch(stub_toolchain, run_dir, "--from", "report", "--to", "report")
    assert done.returncode == 0, done.stderr + done.stdout
    html = (run_dir / "07-report" / "report.html").read_text()
    assert "Helpdesk" in html and "<html" in html.lower()
    markdown = (run_dir / "07-report" / "report.md").read_text()
    assert "0 executed" in markdown and "0 of 0 exported" in markdown
    assert "0 of 1 accepted" in markdown
    state = json.loads((run_dir / "run.json").read_text())["stages"]
    assert {n for n, s in state.items() if s["status"] == "ok"} == {
        "map",
        "analyse",
        "generate",
        "report",
    }
    for stage in ("author", "export", "execute"):
        assert stage not in state
    for stage in ("04-packages", "05-garak-scenarios", "06-garak-reports"):
        assert not (run_dir / stage).exists()
