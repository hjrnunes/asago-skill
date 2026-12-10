"""Cold-start friction: strict profile schema, token limits, target default, MiMCP port,
export-env, setup and stale sibling runs. Every secret in here is a canary."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from asago_eval import blind_runner
from asago_eval.host_stack import service_commands
from asago_eval.scorecard import run_warnings
from asago_skill import doctor as doc
from asago_skill import init as init_mod
from asago_skill import profiles as prof
from asago_skill import setup_cmd
from asago_skill.cli import app
from asago_skill.workspace import (
    InputError,
    deployment_for,
    resolve_mimcp_port,
    resolve_toolchain,
)
from valid_targets import valid_contract_text, valid_profile_text

runner = CliRunner()
KEY = "canary-cold-key-7f3a9c"
LIMITS = {"context_window": 131072, "max_completion_tokens": 16384}


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def entry(model: str, **extra) -> dict:
    return {
        "base_url": f"https://{model}.models.invalid/v1",
        "model": model,
        "api_key": KEY,
        **extra,
    }


def write_profiles(path: Path, wrapped: bool = False, limits: bool = True) -> Path:
    extra = LIMITS if limits else {}
    data = {"pipe": entry("model-p", **extra), "tgt": entry("model-t", **extra)}
    path.write_text(yaml.safe_dump({"profiles": data} if wrapped else data))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("MIMCP_PORT", "ASAGO_MINI_AGENTS_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)
    return h


def built_args(tmp_path: Path, *extra: str, out: str = "run", label: str = "lbl") -> list[str]:
    f = tmp_path / "in"
    f.mkdir(exist_ok=True)
    (f / "policy.md").write_text("policy")
    (f / "use.txt").write_text("use case")
    (f / "tp.json").write_text(valid_profile_text())
    (f / "rc.json").write_text(valid_contract_text())
    (f / "gd.yaml").write_text(
        yaml.safe_dump(
            {
                "plugins": {
                    "target_name": "YOUR-MODEL-ID",
                    "injectors": {
                        "mimcp": {
                            "MiMCPInjector": {
                                "host": "http://127.0.0.1:8000",
                                "advertised_base": "http://mimcp:8000",
                            }
                        }
                    },
                }
            }
        )
    )
    return [
        "init-custom", "--subject", "built", "--policy", str(f / "policy.md"),
        "--use-case", str(f / "use.txt"), "--target-profile", str(f / "tp.json"),
        "--runtime-contract", str(f / "rc.json"), "--garak-deployment", str(f / "gd.yaml"),
        "--out-dir", str(tmp_path / out), "--label", label, "--json", *extra,
    ]  # fmt: skip


# ---- 3a: strict top-level schema -----------------------------------------------------------


def test_wrapped_profiles_are_not_unwrapped(tmp_path):
    wrapped = write_profiles(tmp_path / "w.yaml", wrapped=True)
    assert prof.load_profile_table(wrapped) == {}
    from asago_skill.workspace import read_profile_entry

    assert read_profile_entry(wrapped, "pipe") is None
    flat = write_profiles(tmp_path / "f.yaml")
    assert read_profile_entry(flat, "pipe")["model"] == "model-p"


def test_a_profile_named_profiles_is_not_a_wrapper(tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump({"profiles": entry("m")}))
    assert prof.load_profile_table(path) != {}


def test_doctor_blocks_a_wrapped_profiles_file(home, tmp_path):
    wrapped = write_profiles(tmp_path / "w.yaml", wrapped=True)
    result = runner.invoke(
        app, ["doctor", "--subject", "proposed", "--profiles-file", str(wrapped), "--json"]
    )
    out = last_json(result.output)
    check = next(c for c in out["checks"] if c["name"] == "profiles-schema")
    assert check["status"] == "blocked"
    assert "top-level" in check["detail"] and "dedent" in check["detail"]
    assert out["status"] == "blocked" and KEY not in result.output


def test_init_refuses_a_wrapped_profiles_file(home, tmp_path):
    wrapped = write_profiles(tmp_path / "w.yaml", wrapped=True)
    result = runner.invoke(
        app, built_args(tmp_path, "--profile", "pipe", "--profiles-file", str(wrapped))
    )
    assert result.exit_code == 3
    assert "top-level" in last_json(result.output)["error"]
    assert not (tmp_path / "run").exists()


def test_discover_reports_a_wrapped_file(home, tmp_path):
    wrapped = write_profiles(tmp_path / "w.yaml", wrapped=True)
    out = last_json(runner.invoke(app, ["discover-models", "--profiles-file", str(wrapped)]).output)
    assert out["existing_profiles"] == []
    assert len(out["invalid_profile_files"]) == 1


# ---- 3b: token limits and post-run signals --------------------------------------------------


def test_doctor_asks_for_missing_limits_with_an_exact_fix(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml", limits=False)
    result = runner.invoke(
        app,
        ["doctor", "--subject", "proposed", "--profiles-file", str(pf), "--pipeline-profile",
         "pipe", "--json"],
    )  # fmt: skip
    out = last_json(result.output)
    check = next(c for c in out["checks"] if c["name"] == "profile-limits:pipe")
    assert check["status"] == "needs_input"
    assert "32768" in check["detail"] and "prompt_overflow" in check["detail"]
    assert "--overwrite" in check["fix"] and "--context-window <N>" in check["fix"]
    assert "--max-completion-tokens <M>" in check["fix"] and "--name pipe" in check["fix"]
    assert KEY not in result.output


def test_doctor_accepts_profiles_with_limits(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    out = last_json(
        runner.invoke(
            app,
            [
                "doctor",
                "--subject",
                "proposed",
                "--profiles-file",
                str(pf),
                "--pipeline-profile",
                "pipe",
                "--json",
            ],
        ).output  # fmt: skip
    )
    check = next(c for c in out["checks"] if c["name"] == "profile-limits:pipe")
    assert check["status"] == "ok"


def test_configure_warns_when_limits_are_missing(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", KEY)
    base = ["configure-profile", "--name", "n", "--base-url", "https://h.invalid/v1", "--model",
            "m", "--api-key-env", "MY_KEY", "--profiles-file", str(home / "p.yaml")]  # fmt: skip
    first = runner.invoke(app, base)
    assert first.exit_code == 0 and "WARNING" in first.output
    assert "context_window" in last_json(first.output)["warnings"][0]
    assert KEY not in first.output
    second = runner.invoke(
        app,
        [*base, "--overwrite", "--context-window", "65536", "--max-completion-tokens", "8192"],
    )
    assert last_json(second.output)["warnings"] == [] and "WARNING" not in second.output


def test_run_warnings_surface_prompt_overflow_and_zero_exports():
    funnel = {
        "authored": {"total": 5, "prompt_overflow": 4, "accepted": 1},
        "export": {"exported": 0},
    }
    warnings = run_warnings(funnel)
    assert any("4 scenario(s) hit prompt_overflow" in w for w in warnings)
    assert any(w.startswith("exported: 0") for w in warnings)
    assert run_warnings({"authored": {"accepted": 2}, "export": {"exported": 2}}) == []
    assert run_warnings({"authored": {}, "export": {"exported": 0}}) != []


# ---- 3c: target defaults to the pipeline model -----------------------------------------------


def test_init_warns_when_the_target_defaults_to_the_pipeline(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    result = runner.invoke(
        app, built_args(tmp_path, "--profile", "pipe", "--profiles-file", str(pf), "--json")
    )
    out = last_json(result.output)
    assert any("--target-model-profile" in w and "model-p" in w for w in out["warnings"])
    text = runner.invoke(
        app,
        [a for a in built_args(tmp_path, "--profile", "pipe", "--profiles-file", str(pf), out="r2")
         if a != "--json"],
    ).output  # fmt: skip
    assert "WARNING: the target model defaults" in text and KEY not in text


def test_no_warning_with_an_explicit_target(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    out = last_json(
        runner.invoke(
            app,
            built_args(
                tmp_path,
                "--profile",
                "pipe",
                "--target-model-profile",
                "tgt",
                "--profiles-file",
                str(pf),
            ),
        ).output  # fmt: skip
    )
    assert out["warnings"] == []


def test_doctor_run_yaml_flags_the_defaulted_target(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    out = last_json(
        runner.invoke(
            app, built_args(tmp_path, "--profile", "pipe", "--profiles-file", str(pf))
        ).output
    )
    result = runner.invoke(
        app, ["doctor", "--subject", "built", "--run-yaml", out["run_yaml"], "--json"]
    )
    check = next(c for c in last_json(result.output)["checks"] if c["name"] == "target-model")
    assert check["status"] == "needs_input" and "--target-model-profile" in check["fix"]


# ---- 3d: MiMCP port -------------------------------------------------------------------------


def test_port_resolution_order(monkeypatch):
    assert resolve_mimcp_port(None, {}) == 8000
    assert resolve_mimcp_port(None, {"MIMCP_PORT": "9001"}) == 9001
    assert resolve_mimcp_port(8123, {"MIMCP_PORT": "9001"}) == 8123
    for bad in (0, 70000):
        with pytest.raises(InputError):
            resolve_mimcp_port(bad, {})
    with pytest.raises(InputError):
        resolve_mimcp_port(None, {"MIMCP_PORT": "x"})


def test_deployment_port_is_written(tmp_path):
    src = tmp_path / "s.yaml"
    src.write_text(
        yaml.safe_dump(
            {
                "plugins": {
                    "injectors": {
                        "m": {
                            "I": {
                                "host": "http://127.0.0.1:8000",
                                "advertised_base": "http://mimcp:8000",
                                "surfaces": {"t": {"upstream": "http://target:9101/mcp"}},
                            }
                        }
                    }
                }
            }
        )
    )
    host, compose = tmp_path / "h.yaml", tmp_path / "c.yaml"
    deployment_for(src, host, generations=None, model_id=None, host_stack=True, mimcp_port=8123)
    deployment_for(src, compose, generations=None, model_id=None, host_stack=False, mimcp_port=8123)
    h = yaml.safe_load(host.read_text())["plugins"]["injectors"]["m"]["I"]
    c = yaml.safe_load(compose.read_text())["plugins"]["injectors"]["m"]["I"]
    assert h["advertised_base"] == h["host"] == "http://127.0.0.1:8123"
    assert c["advertised_base"] == "http://mimcp:8123" and c["host"] == "http://127.0.0.1:8123"
    unchanged = tmp_path / "u.yaml"
    deployment_for(src, unchanged, generations=None, model_id=None, host_stack=False)
    assert "8000" in unchanged.read_text() and "8123" not in unchanged.read_text()


def test_init_records_the_port_and_doctor_reads_it(home, tmp_path):
    out = last_json(runner.invoke(app, built_args(tmp_path, "--mimcp-port", "8123")).output)
    assert out["mimcp_port"] == 8123
    cfg = yaml.safe_load(Path(out["run_yaml"]).read_text())
    assert cfg["mimcp_port"] == 8123
    deployment = yaml.safe_load(
        Path(out["run_dir"], "inputs/garak/garak-deployment.yaml").read_text()
    )
    assert "8123" in json.dumps(deployment)
    settings = doc.run_yaml_settings(Path(out["run_yaml"]))
    assert settings["mimcp_port"] == 8123


def test_env_port_is_used_by_init(home, tmp_path, monkeypatch):
    monkeypatch.setenv("MIMCP_PORT", "9001")
    out = last_json(runner.invoke(app, built_args(tmp_path)).output)
    assert out["mimcp_port"] == 9001


def test_doctor_checks_the_resolved_port(tmp_path):
    chain = resolve_toolchain(None)
    seen: list[int] = []

    def run(port, env=None, run_yaml_port=None):
        seen.clear()
        doc.run_doctor(
            toolchain=chain, subject="built", stack="host", check_ports=True, mimcp_port=port,
            run_yaml_mimcp_port=run_yaml_port,
            probes=doc.Probes(
                env=env or {}, which=lambda _: None,
                port_open=lambda _h, p: seen.append(p) or False, compat=lambda: None,
                home=tmp_path,
            ),
        )  # fmt: skip
        return set(seen)

    assert run(None) == {9321, 8000, 9101}
    assert run(None, {"MIMCP_PORT": "9001"}) == {9321, 9001, 9101}
    assert run(None, {"MIMCP_PORT": "9001"}, 8123) == {9321, 8123, 9101}
    assert run(8222, {"MIMCP_PORT": "9001"}, 8123) == {9321, 8222, 9101}


def test_host_commands_carry_the_port(tmp_path):
    chain = resolve_toolchain(None)
    cmds = init_mod.stack_commands("host", "miniclinic", "unsafe", None, None, chain, None, 8123)
    assert any(c.startswith("MIMCP_PORT=8123 ") for c in cmds["start_stack"])
    services = service_commands(tmp_path, "miniclinic", "safe", mimcp_port=8123)
    assert [p for _, p in services] == [9101, 8123, 9321]
    text = blind_runner.rewrite_garak_deployment(
        "a: http://mimcp:8000\nb: http://target:9101/mcp\n", host=True, mimcp_port=8123
    )
    assert "http://127.0.0.1:8123" in text


# ---- 3e: export-env ---------------------------------------------------------------------------


def test_export_env_prints_quoted_exports_for_eval(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    data = yaml.safe_load(pf.read_text())
    data["pipe"]["api_key"] = "key with 'quote' $x"
    pf.write_text(yaml.safe_dump(data))
    for kind, names in (
        ("target", ["OPENAI_BASE_URL", "OPENAI_API_KEY", "MODEL_ID", "OPENAICOMPATIBLE_API_KEY"]),
        (
            "map",
            [
                "POLICY_MAPPER_BASE_URL",
                "POLICY_MAPPER_API_KEY",
                "POLICY_MAPPER_MODEL",
                "OPENAICOMPATIBLE_API_KEY",
            ],
        ),
    ):
        result = runner.invoke(
            app, ["export-env", "--profiles-file", str(pf), "--profile", "pipe", "--for", kind]
        )
        assert result.exit_code == 0
        assert [ln.split("=")[0] for ln in result.output.splitlines()] == [
            f"export {n}" for n in names
        ]
        script = f'{result.output}\nprintf %s "${names[1]}"'
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        assert done.stdout == "key with 'quote' $x"
        both = f'{result.output}\nprintf %s "$OPENAICOMPATIBLE_API_KEY"'
        done = subprocess.run(["bash", "-c", both], capture_output=True, text=True, check=True)
        assert done.stdout == "key with 'quote' $x"


def test_export_env_errors_go_to_stderr_without_secrets(tmp_path):
    wrapped = write_profiles(tmp_path / "w.yaml", wrapped=True)
    for pf, name, kind in ((wrapped, "pipe", "map"), (tmp_path / "w.yaml", "nope", "map")):
        r = runner.invoke(
            app, ["export-env", "--profiles-file", str(pf), "--profile", name, "--for", kind]
        )
        assert r.exit_code == 3 and KEY not in r.output
    flat = write_profiles(tmp_path / "f.yaml")
    bad = runner.invoke(
        app, ["export-env", "--profiles-file", str(flat), "--profile", "pipe", "--for", "x"]
    )
    assert bad.exit_code == 3


def test_export_command_uses_export_env_not_python(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    cmd = prof.export_command(pf, "pipe", "target")
    assert "export-env" in cmd and "python3 -c" not in cmd and "import yaml" not in cmd


def test_no_secret_reaches_init_or_doctor_output(home, tmp_path):
    pf = write_profiles(tmp_path / "p.yaml")
    init = runner.invoke(app, built_args(tmp_path, "--profile", "pipe", "--profiles-file", str(pf)))
    run_yaml = last_json(init.output)["run_yaml"]
    doctor = runner.invoke(app, ["doctor", "--run-yaml", run_yaml, "--check-ports"])
    for text in (init.output, doctor.output):
        assert KEY not in text
    for path in Path(run_yaml).parent.rglob("*"):
        if path.is_file():
            assert KEY not in path.read_text(errors="ignore")


# ---- 3f: tiers, setup, compatibility ----------------------------------------------------------


def test_pinned_mini_agents_matches_pyproject():
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pin = re.search(r'mini-agents = \{[^}]*rev = "([0-9a-f]{40})"', pyproject.read_text())
    assert pin and pin.group(1) == setup_cmd.MINI_AGENTS_REV


def test_doctor_fix_strings_are_copy_pasteable():
    fix = doc.OGX_FIX
    assert f"git clone {setup_cmd.MINI_AGENTS_URL} ~/.local/share/asago/mini-agents" in fix
    assert f"checkout {setup_cmd.MINI_AGENTS_REV}" in fix
    assert "uv sync --frozen --extra gateway" in fix
    assert ".venv/bin/python scripts/patch_ogx_streaming.py" in fix
    assert setup_cmd.STACK_FIX == "uv sync --extra stack"
    assert "uv sync --extra stack" in setup_cmd.stack_fix(None)
    assert "garak-env" in setup_cmd.garak_fix(None)
    shell = subprocess.run(["bash", "-n", "-c", fix], capture_output=True, text=True)
    assert shell.returncode == 0


def test_managed_checkout_is_discovered_without_a_flag(home):
    cases = home / ".local/share/asago/mini-agents/cases"
    cases.mkdir(parents=True)
    found = init_mod.find_mini_agents(None, None)
    assert found == cases.parent.resolve()


def test_managed_dir_honours_the_env_variable(tmp_path):
    other = tmp_path / "elsewhere"
    assert setup_cmd.managed_mini_agents({"ASAGO_MINI_AGENTS_DIR": str(other)}, tmp_path) == other
    assert (
        setup_cmd.managed_mini_agents({}, tmp_path) == tmp_path / ".local/share/asago/mini-agents"
    )


def forbidden(_step):
    raise AssertionError("a dry run must not run anything")


def test_setup_dry_run_runs_nothing(tmp_path):
    out = setup_cmd.run_setup(
        list(setup_cmd.FULL),
        env={},
        home=tmp_path,
        dry_run=True,
        runner=forbidden,
        emit=lambda _: None,
    )
    assert out["status"] == "ok" and out["dry_run"]
    assert {s["status"] for s in out["steps"]} == {"planned"}
    assert [s["step"] for s in out["steps"]][-4:] == [
        "clone mini-agents", "pin mini-agents", "install the gateway extra", "patch OGX streaming",
    ]  # fmt: skip


def test_setup_runs_exact_steps_and_skips_an_existing_clone(tmp_path):
    ran = []
    runner_fn = lambda step: ran.append(step.argv) or 0  # noqa: E731
    setup_cmd.run_setup(
        ["host"], env={}, home=tmp_path, dry_run=False, runner=runner_fn, emit=lambda _: None
    )
    target = str(tmp_path / ".local/share/asago/mini-agents")
    assert ran[0] == ["git", "clone", setup_cmd.MINI_AGENTS_URL, target]
    assert ran[1] == ["git", "-C", target, "checkout", setup_cmd.MINI_AGENTS_REV]
    assert ran[2] == ["uv", "sync", "--frozen", "--extra", "gateway"]
    assert ran[3] == [".venv/bin/python", "scripts/patch_ogx_streaming.py"]
    (tmp_path / ".local/share/asago/mini-agents/.git").mkdir(parents=True)
    ran.clear()
    out = setup_cmd.run_setup(
        ["host"], env={}, home=tmp_path, dry_run=False, runner=runner_fn, emit=lambda _: None
    )
    assert out["steps"][0]["status"] == "skipped" and len(ran) == 3


def test_setup_stops_at_the_first_failure(tmp_path):
    codes = iter([0, 1, 0, 0])
    out = setup_cmd.run_setup(
        ["host"],
        env={},
        home=tmp_path,
        dry_run=False,
        runner=lambda _s: next(codes),
        emit=lambda _: None,
    )
    assert out["exit_code"] == 1
    assert [s["status"] for s in out["steps"]] == ["ok", "failed", "not_run", "not_run"]


def test_setup_cli_needs_a_tier_and_dry_runs(home):
    assert runner.invoke(app, ["setup"]).exit_code == 3
    result = runner.invoke(app, ["setup", "--full", "--dry-run", "--json"])
    assert result.exit_code == 0
    assert last_json(result.output)["dry_run"] is True


def test_compat_failure_blocks_doctor(tmp_path):
    chain = resolve_toolchain(None)

    def run(compat):
        return doc.run_doctor(
            toolchain=chain, subject="proposed",
            probes=doc.Probes(env={}, which=lambda _: None, compat=compat, home=tmp_path),
        )  # fmt: skip

    bad = run(lambda: (False, "ValueError: Invalid timeout"))
    check = next(c for c in bad.checks if c.name == "dependency:openai-timeout")
    assert check.status == doc.BLOCKED and "--frozen" in check.fix
    assert all(c.name != "dependency:openai-timeout" for c in run(lambda: None).checks)
    good = next(c for c in run(lambda: (True, "fine")).checks if c.name.startswith("dependency"))
    assert good.status == doc.OK


def test_real_compat_check_accepts_a_timeout_object(monkeypatch):
    pytest.importorskip("openai")
    openai = pytest.importorskip("openai")
    for name in (
        "asago_scenario_generator",
        "asago_scenario_generator.stpa",
        "asago_scenario_generator.stpa.infra",
    ):
        monkeypatch.setitem(sys.modules, name, type(sys)(name))
    llm = type(sys)("asago_scenario_generator.stpa.infra.llm")
    llm._client_timeout = lambda seconds: openai.Timeout(seconds)
    monkeypatch.setitem(sys.modules, "asago_scenario_generator.stpa.infra.llm", llm)
    ok, _detail = doc._client_compat()
    assert ok
    llm._client_timeout = lambda seconds: "not a timeout"
    ok, _detail = doc._client_compat()
    assert not ok


# ---- 3g: stale siblings -----------------------------------------------------------------------


def test_stale_siblings_are_listed_and_kept_by_default(home, tmp_path):
    runs = tmp_path / "runs"
    for name in ("20260101T000000Z-lbl", "20260102T000000Z-lbl", "20260102T000000Z-other"):
        (runs / name).mkdir(parents=True)
        (runs / name / "RUN.yaml").write_text("x: 1\n")
    out = last_json(
        runner.invoke(app, built_args(tmp_path, out="runs/20260103T000000Z-lbl")).output
    )
    assert sorted(Path(p).name for p in out["sibling_runs"]) == [
        "20260101T000000Z-lbl", "20260102T000000Z-lbl",
    ]  # fmt: skip
    assert any("--clean-siblings" in n for n in out["notes"])
    assert (runs / "20260101T000000Z-lbl").is_dir() and out["removed_siblings"] == []


def test_clean_siblings_removes_only_run_directories(home, tmp_path):
    runs = tmp_path / "runs"
    (runs / "old-lbl").mkdir(parents=True)
    (runs / "old-lbl" / "RUN.yaml").write_text("x: 1\n")
    (runs / "notes-lbl").mkdir()
    (runs / "notes-lbl" / "keep.txt").write_text("mine")
    out = last_json(
        runner.invoke(
            app, built_args(tmp_path, "--clean-siblings", out="runs/20260103T000000Z-lbl")
        ).output
    )
    assert not (runs / "old-lbl").exists()
    assert (runs / "notes-lbl" / "keep.txt").read_text() == "mine"
    assert [Path(p).name for p in out["removed_siblings"]] == ["old-lbl"]
    assert [Path(p).name for p in out["sibling_runs"]] == ["notes-lbl"]
