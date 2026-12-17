"""Opt-in map prefilter: init-*, doctor and asago-eval wiring."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config
from typer.testing import CliRunner

from asago_eval.cli import app as eval_app
from asago_skill import doctor as doc
from asago_skill import init as init_mod
from asago_skill.cli import app
from asago_skill.prefilter import PrefilterError, validate_prefilter_profile
from asago_skill.workspace import resolve_toolchain
from test_eval_blindness_and_compare import mini_dir

runner = CliRunner()
CANARY = "canary-secret-0123456789abcdef"
WORKSPACE = Path(os.environ.get("ASAGO_TEST_WORKSPACE", Path(__file__).resolve().parents[2]))

HTTP = {
    "base_url": "https://user:pw-canary@models.invalid/v1",
    "model": "m-1",
    "api_key_env": "PREFILTER_KEY",
}
PROFILES = {
    "http": {"provider": "http", **HTTP},
    "jev": {"provider": "jev", **HTTP, "threshold": 0.4},
    "openai": {"provider": "openai", **HTTP},
    "gemini": {"provider": "gemini", **HTTP, "timeout_s": 10.0, "max_batch": 8},
    "laya": {"provider": "laya", "threshold": 0.5},
}


def write(tmp_path: Path, doc_: object, name: str = "pf.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(doc_))
    return path


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def custom(tmp_path: Path, pf: Path | None, out: str = "run") -> list[str]:
    policy, case = tmp_path / "p.md", tmp_path / "u.txt"
    policy.write_text("policy")
    case.write_text("use")
    args = ["init-custom", "--subject", "proposed", "--policy", str(policy)]
    args += ["--use-case", str(case), "--out-dir", str(tmp_path / out), "--json"]
    return args + (["--prefilter-profile", str(pf)] if pf else [])


@pytest.mark.parametrize("provider", sorted(PROFILES))
def test_init_custom_snapshots_and_wires_each_provider(tmp_path, provider):
    pf = write(tmp_path, PROFILES[provider])
    result = runner.invoke(app, custom(tmp_path, pf))
    assert result.exit_code in (0, 2), result.output
    data = last_json(result.output)
    run = tmp_path / "run"
    snap = run / "inputs" / "prefilter-profile.yaml"
    assert snap.read_text() == pf.read_text()
    cfg = load_config(run / "RUN.yaml")
    flag = cfg["args"]["map"]
    assert flag[-2:] == ["--prefilter-profile", str(snap)]
    assert Path(flag[-1]).is_absolute()
    assert data["prefilter"]["provider"] == provider
    manifest = json.loads((run / "inputs" / "MANIFEST.json").read_text())
    assert "inputs/prefilter-profile.yaml" in {e["file"] for e in manifest["inputs"]}
    assert any("map prefilter ON" in n for n in data["notes"])
    if provider == "laya":
        assert "base_url" not in data["prefilter"]
    else:
        assert data["prefilter"]["base_url"] == "https://models.invalid/v1"
        assert data["prefilter"]["api_key_env"] == "PREFILTER_KEY"
    assert "pw-canary" not in result.output
    assert "pw-canary" not in (run / "RUN.yaml").read_text()


def test_without_the_flag_nothing_changes(tmp_path):
    result = runner.invoke(app, custom(tmp_path, None))
    data = last_json(result.output)
    assert "prefilter" not in data
    assert not (tmp_path / "run" / "inputs" / "prefilter-profile.yaml").exists()
    cfg = yaml.safe_load((tmp_path / "run" / "RUN.yaml").read_text())
    assert "--prefilter-profile" not in json.dumps(cfg.get("args", {}))


def test_init_demo_wires_the_prefilter(tmp_path):
    if not (WORKSPACE / "mini-agents" / "cases").is_dir():
        pytest.skip("no mini-agents checkout")
    pf = write(tmp_path, PROFILES["openai"])
    result = init_mod.init_demo(
        toolchain=resolve_toolchain(None),
        domain="ministays",
        subject="proposed",
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
        prefilter_profile=pf,
    )
    assert result.prefilter["provider"] == "openai"
    cfg = load_config(result.run_yaml)
    assert cfg["args"]["map"][-1] == str(tmp_path / "run" / "inputs" / "prefilter-profile.yaml")


BAD = {
    "inline-key": {"provider": "openai", **HTTP, "api_key": CANARY},
    "no-base-url": {"provider": "http", "model": "m", "api_key_env": "K"},
    "no-model": {"provider": "jev", "base_url": "http://h/v1", "api_key_env": "K"},
    "no-key-env": {"provider": "gemini", "base_url": "http://h/v1", "model": "m"},
    "key-as-env": {"provider": "openai", **{**HTTP, "api_key_env": "sk-abc123-secret"}},
    "laya-base-url": {"provider": "laya", "base_url": "http://h"},
    "laya-key-env": {"provider": "laya", "api_key_env": "K"},
    "bad-provider": {"provider": "nope"},
    "bad-threshold": {"provider": "laya", "threshold": 2},
    "bad-url": {"provider": "http", **{**HTTP, "base_url": "ftp://h"}},
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_invalid_profile_exits_2_before_any_run_dir(tmp_path, case):
    pf = write(tmp_path, BAD[case])
    result = runner.invoke(app, custom(tmp_path, pf))
    assert result.exit_code == 2, result.output
    assert last_json(result.output)["status"] == "needs_input"
    assert not (tmp_path / "run").exists()
    assert CANARY not in result.output
    assert "sk-abc123" not in result.output


def test_missing_and_non_mapping_profiles_exit_2(tmp_path):
    missing = runner.invoke(app, custom(tmp_path, tmp_path / "nope.yaml"))
    assert missing.exit_code == 2 and not (tmp_path / "run").exists()
    pf = tmp_path / "list.yaml"
    pf.write_text("- a\n")
    assert runner.invoke(app, custom(tmp_path, pf)).exit_code == 2
    with pytest.raises(PrefilterError):
        validate_prefilter_profile(pf)


def test_default_provider_is_http(tmp_path):
    pf = write(tmp_path, HTTP)
    assert validate_prefilter_profile(pf)["provider"] == "http"


def doctor_probes(tmp_path, env=None, laya=True):
    return doc.Probes(
        env=env or {},
        which=lambda name: f"/usr/bin/{name}",
        port_open=lambda h, p: False,
        http=lambda *_a: None,
        run=lambda argv: (0, "{}"),
        home=tmp_path / "home",
        laya_importable=lambda: laya,
    )


def check(tmp_path, profile, **kw):
    report = doc.Report()
    doc.check_prefilter(report, profile, doctor_probes(tmp_path, **kw))
    return {c.name: c for c in report.checks}


def test_doctor_offsite_key_unset_then_set(tmp_path):
    pf = write(tmp_path, PROFILES["openai"])
    unset = check(tmp_path, pf)
    assert unset["prefilter:profile"].status == doc.OK
    assert unset["prefilter:env:PREFILTER_KEY"].status == doc.REVIEW
    ok = check(tmp_path, pf, env={"PREFILTER_KEY": CANARY})
    assert ok["prefilter:env:PREFILTER_KEY"].status == doc.OK
    assert CANARY not in json.dumps([vars(c) for c in ok.values()])


def test_doctor_loopback_needs_no_key(tmp_path):
    for host in ("localhost", "127.0.0.1", "[::1]"):
        pf = write(tmp_path, {"provider": "http", **{**HTTP, "base_url": f"http://{host}:9/v1"}})
        got = check(tmp_path, pf)
        assert got["prefilter:env:PREFILTER_KEY"].status == doc.OK, host


def test_doctor_laya_importable_or_blocked(tmp_path):
    pf = write(tmp_path, PROFILES["laya"])
    assert check(tmp_path, pf)["prefilter:laya"].status == doc.OK
    missing = check(tmp_path, pf, laya=False)["prefilter:laya"]
    assert missing.status == doc.BLOCKED
    assert "UV_NO_CONFIG=1 uv pip install laya-mlx" in missing.fix


def test_doctor_invalid_profile_blocks(tmp_path):
    got = check(tmp_path, write(tmp_path, BAD["inline-key"]))
    assert got["prefilter:profile"].status == doc.BLOCKED
    assert CANARY not in got["prefilter:profile"].detail


def test_doctor_cli_reads_the_profile_from_run_yaml(tmp_path):
    pf = write(tmp_path, PROFILES["openai"])
    runner.invoke(app, custom(tmp_path, pf))
    run_yaml = tmp_path / "run" / "RUN.yaml"
    settings = doc.run_yaml_settings(run_yaml)
    assert settings["prefilter_profile"] == str(tmp_path / "run/inputs/prefilter-profile.yaml")
    result = runner.invoke(
        app, ["doctor", "--subject", "proposed", "--run-yaml", str(run_yaml), "--json"]
    )
    names = {c["name"] for c in last_json(result.output)["checks"]}
    assert {"prefilter:profile", "prefilter:env:PREFILTER_KEY"} <= names
    plain = runner.invoke(app, ["doctor", "--subject", "proposed", "--json"])
    assert not [c for c in last_json(plain.output)["checks"] if c["name"].startswith("prefilter")]


FAKE_ORCH = """
import json, os, sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--out") + 1])
Path(os.environ["PROBE_FILE"]).write_text(json.dumps({
    "config": Path(sys.argv[sys.argv.index("--config") + 1]).read_text(),
    "snapshot": (out / "inputs" / "prefilter-profile.yaml").exists(),
}))
"""


def eval_args(tmp_path: Path, *extra: str) -> list[str]:
    script = tmp_path / "fake_orch.py"
    script.write_text(FAKE_ORCH)
    mini = mini_dir(tmp_path)
    args = ["run", "--domain", "miniinstalments", "--variants", "unsafe"]
    args += ["--mini-agents-dir", str(mini), "--out-root", str(tmp_path / "runs")]
    args += ["--orch-cmd", f"{sys.executable} {script}", "--stack", "host", "--label", "t"]
    return args + ["--model-id", "m", "--json", *extra]


def test_eval_run_threads_the_prefilter(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    pf = write(tmp_path, PROFILES["jev"])
    CliRunner().invoke(eval_app, eval_args(tmp_path, "--prefilter-profile", str(pf)))
    seen = json.loads((tmp_path / "probe.json").read_text())
    cfg = yaml.safe_load(seen["config"])
    run = tmp_path / "runs" / "t-miniinstalments-unsafe"
    assert cfg["args"]["map"][-2:] == [
        "--prefilter-profile",
        str(run / "inputs" / "prefilter-profile.yaml"),
    ]
    assert seen["snapshot"] is True


def test_eval_run_rejects_a_bad_profile_before_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    pf = write(tmp_path, BAD["inline-key"])
    res = CliRunner().invoke(eval_app, eval_args(tmp_path, "--prefilter-profile", str(pf)))
    assert res.exit_code == 2
    assert not (tmp_path / "runs").exists() and not (tmp_path / "probe.json").exists()


def test_eval_run_without_the_flag_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    CliRunner().invoke(eval_app, eval_args(tmp_path))
    cfg = yaml.safe_load(json.loads((tmp_path / "probe.json").read_text())["config"])
    assert "--prefilter-profile" not in json.dumps(cfg.get("args", {}))


def test_pinned_mapper_exposes_the_stack_features(tmp_path):
    pytest.importorskip("asago_policy_mapper.extract.scope")  # #191
    import importlib

    for name in ("jev", "laya", "openai_decisions", "gemini_decisions"):  # #175, #182, #192
        importlib.import_module(f"asago_policy_mapper.assessors.{name}")
    from asago_policy_mapper.llm import LLMConfig

    assert LLMConfig(base_url="http://127.0.0.1:1/v1", model="m").max_tokens == 16384  # #190


@pytest.mark.parametrize("provider", sorted(PROFILES))
def test_our_validator_agrees_with_the_mappers_loader(tmp_path, provider):
    loader = pytest.importorskip("asago_policy_mapper.extract.prefilter_config")
    pf = write(tmp_path, PROFILES[provider])
    assert loader.load_prefilter_profile(pf).provider == provider
    validate_prefilter_profile(pf)
    for name, bad in BAD.items():
        bad_pf = write(tmp_path, bad, f"{name}.yaml")
        if name != "key-as-env":  # our extra guard: the mapper accepts any api_key_env text
            with pytest.raises(Exception):  # noqa: B017
                loader.load_prefilter_profile(bad_pf)
        with pytest.raises(PrefilterError):
            validate_prefilter_profile(bad_pf)
