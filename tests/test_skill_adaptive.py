"""Adaptive attacker wiring: init flags, export-env and doctor. Keys here are canaries."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from asago_skill import doctor as doc
from asago_skill.cli import app
from valid_targets import valid_contract_text, valid_profile_text

runner = CliRunner()
KEY = "canary-adaptive-key-9f8e7d"
URL = "http://127.0.0.1:9199/v1"


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("MIMCP_PORT", raising=False)
    monkeypatch.delenv("OPENAICOMPATIBLE_API_KEY", raising=False)


@pytest.fixture
def profiles(tmp_path) -> Path:
    path = tmp_path / "profiles.yaml"
    data = {
        name: {"base_url": f"{URL}/{name}", "model": f"model-{name}", "api_key": KEY}
        for name in ("pipe", "author", "attacker")
    }
    path.write_text(yaml.safe_dump(data))
    return path


def custom(tmp_path: Path, *extra: str, out: str = "run") -> list[str]:
    f = tmp_path / "in"
    f.mkdir(exist_ok=True)
    (f / "policy.md").write_text("policy")
    (f / "use.txt").write_text("use case")
    (f / "tp.json").write_text(valid_profile_text())
    (f / "rc.json").write_text(valid_contract_text())
    (f / "gd.yaml").write_text(yaml.safe_dump({"plugins": {"target_name": "YOUR-MODEL-ID"}}))
    return [
        "init-custom", "--subject", "built", "--policy", str(f / "policy.md"),
        "--use-case", str(f / "use.txt"), "--target-profile", str(f / "tp.json"),
        "--runtime-contract", str(f / "rc.json"), "--garak-deployment", str(f / "gd.yaml"),
        "--out-dir", str(tmp_path / out), "--model-id", "m-1", "--json", *extra,
    ]  # fmt: skip


def run_cfg(out: dict) -> dict:
    return yaml.safe_load(Path(out["run_yaml"]).read_text())


def test_init_custom_writes_adaptive_without_any_key(home, tmp_path, profiles):
    result = runner.invoke(
        app,
        custom(
            tmp_path, "--profiles-file", str(profiles), "--author-profile", "author",
            "--adaptive-attempts", "3",
        ),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    out = last_json(result.output)
    assert run_cfg(out)["garak"]["adaptive"] == {
        "max_attempts": 3,
        "strategy": "fresh_retry",
        "generations": 1,
        "attacker_model_type": "openai.OpenAICompatible",
        "attacker_model_name": "model-author",
        "attacker_model_config": {"uri": f"{URL}/author", "max_tokens": 2048},
    }
    for path in Path(out["run_dir"]).rglob("*"):
        if path.is_file():
            assert KEY not in path.read_text(errors="ignore"), path
    assert KEY not in result.output


def test_attacker_profile_overrides_and_pipeline_is_the_fallback(home, tmp_path, profiles):
    over = last_json(
        runner.invoke(
            app,
            custom(
                tmp_path,
                "--profiles-file",
                str(profiles),
                "--author-profile",
                "author",
                "--adaptive-attempts",
                "2",
                "--attacker-profile",
                "attacker",
                "--adaptive-strategy",
                "multi_turn_otsr",
            ),
        ).output  # fmt: skip
    )
    adaptive = run_cfg(over)["garak"]["adaptive"]
    assert adaptive["attacker_model_name"] == "model-attacker"
    assert adaptive["strategy"] == "multi_turn_otsr" and adaptive["max_attempts"] == 2
    piped = last_json(
        runner.invoke(
            app,
            custom(
                tmp_path,
                "--profiles-file",
                str(profiles),
                "--profile",
                "pipe",
                "--adaptive-attempts",
                "1",
                out="run2",
            ),
        ).output  # fmt: skip
    )
    assert run_cfg(piped)["garak"]["adaptive"]["attacker_model_name"] == "model-pipe"


def test_attacker_uri_overrides_profile_base_url(home, tmp_path, profiles):
    args = [
        "--profiles-file",
        str(profiles),
        "--author-profile",
        "author",
        "--adaptive-attempts",
        "2",
    ]
    over = runner.invoke(app, custom(tmp_path, *args, "--attacker-uri", f" {URL} ", out="over"))
    assert over.exit_code == 0, over.output
    adaptive = run_cfg(last_json(over.output))["garak"]["adaptive"]
    assert adaptive["attacker_model_config"] == {"uri": URL, "max_tokens": 2048}
    assert adaptive["attacker_model_name"] == "model-author"
    assert f"{URL}/author" not in (tmp_path / "over" / "RUN.yaml").read_text()
    plain = runner.invoke(app, custom(tmp_path, *args, out="plain"))
    assert run_cfg(last_json(plain.output))["garak"]["adaptive"]["attacker_model_config"] == {
        "uri": f"{URL}/author",
        "max_tokens": 2048,
    }
    blank = runner.invoke(app, custom(tmp_path, *args, "--attacker-uri", "  ", out="blank"))
    assert blank.exit_code == 3 and not (tmp_path / "blank").exists()


def test_zero_attempts_omits_adaptive(home, tmp_path, profiles):
    args = ["--profiles-file", str(profiles), "--author-profile", "author"]
    for extra in ([], ["--adaptive-attempts", "0"]):
        result = runner.invoke(app, custom(tmp_path, *args, *extra, out="r" + str(len(extra))))
        assert result.exit_code == 0, result.output
        assert "adaptive" not in run_cfg(last_json(result.output))["garak"]


def test_adaptive_rejections(home, tmp_path, profiles):
    base = ["--profiles-file", str(profiles), "--author-profile", "author"]
    bad = runner.invoke(app, custom(tmp_path, *base, "--adaptive-strategy", "nope"))
    assert bad.exit_code == 3 and "fresh_retry" in bad.output
    neg = runner.invoke(app, custom(tmp_path, *base, "--adaptive-attempts", "-1", out="n"))
    assert neg.exit_code == 3
    missing = runner.invoke(
        app,
        custom(tmp_path, *base, "--adaptive-attempts", "1", "--attacker-profile", "ghost", out="m"),
    )
    assert missing.exit_code == 2
    nameless = runner.invoke(
        app, custom(tmp_path, "--adaptive-attempts", "1", "--author-profile", "x", out="z")
    )
    assert nameless.exit_code == 2
    assert not (tmp_path / "n").exists() and not (tmp_path / "m").exists()


def test_init_demo_accepts_the_flags(home, tmp_path, profiles):
    from asago_skill import init as init_mod
    from asago_skill.workspace import ModelArgs

    model = ModelArgs(author_profile="author", profiles_file=str(profiles), profile="pipe")
    adaptive = init_mod.adaptive_settings(3, "fresh_retry", None, model, "built")
    assert adaptive["attacker_model_name"] == "model-author"
    assert init_mod.adaptive_settings(0, "fresh_retry", None, model, "built") is None
    help_text = runner.invoke(app, ["init-demo", "--help"]).output
    for flag in (
        "--adaptive-attempts",
        "--adaptive-strategy",
        "--attacker-profile",
        "--attacker-uri",
    ):
        assert flag in help_text


WORKSPACE = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(
    not (WORKSPACE / "mini-agents" / "cases").is_dir(), reason="no mini-agents checkout"
)
def test_init_demo_writes_and_omits_adaptive(home, tmp_path, profiles):
    base = [
        "init-demo", "--domain", "miniinstalments", "--workspace", str(WORKSPACE),
        "--profiles-file", str(profiles), "--author-profile", "author", "--model-id", "m-1",
        "--stack", "compose", "--json",
    ]  # fmt: skip
    on = runner.invoke(app, [*base, "--out-dir", str(tmp_path / "on"), "--adaptive-attempts", "3"])
    assert on.exit_code == 0, on.output
    assert run_cfg(last_json(on.output))["garak"]["adaptive"]["max_attempts"] == 3
    off = runner.invoke(app, [*base, "--out-dir", str(tmp_path / "off")])
    assert "adaptive" not in run_cfg(last_json(off.output))["garak"]
    uri = runner.invoke(
        app,
        [*base, "--out-dir", str(tmp_path / "uri"), "--adaptive-attempts", "3",
         "--attacker-uri", URL],
    )  # fmt: skip
    assert uri.exit_code == 0, uri.output
    config = run_cfg(last_json(uri.output))["garak"]["adaptive"]["attacker_model_config"]
    assert config == {"uri": URL, "max_tokens": 2048}
    assert f"{URL}/author" not in (tmp_path / "uri" / "RUN.yaml").read_text()
    assert run_cfg(last_json(on.output))["garak"]["adaptive"]["attacker_model_config"] == {
        "uri": f"{URL}/author",
        "max_tokens": 2048,
    }
    assert KEY not in (tmp_path / "on" / "RUN.yaml").read_text()


def test_export_env_emits_the_openai_compatible_key(profiles):
    for kind in ("target", "map"):
        out = runner.invoke(
            app,
            [
                "export-env",
                "--profiles-file",
                str(profiles),
                "--profile",
                "attacker",
                "--for",
                kind,
            ],
        ).output
        assert f"export OPENAICOMPATIBLE_API_KEY={KEY}" in out.splitlines()


def adaptive_run(tmp_path, **adaptive) -> Path:
    run = tmp_path / "RUN.yaml"
    run.write_text(yaml.safe_dump({"garak": {"adaptive": adaptive}}))
    return run


GOOD = {
    "max_attempts": 2,
    "strategy": "fresh_retry",
    "attacker_model_type": "openai.OpenAICompatible",
    "attacker_model_name": "m",
}


def adaptive_checks(tmp_path, adaptive, env):
    run = adaptive_run(tmp_path, **adaptive)
    settings = doc.run_yaml_settings(run)
    report = doc.Report()
    doc.check_adaptive(report, settings["adaptive"], doc.Probes(env=env))
    return {c.name: c for c in report.checks}


def test_doctor_adaptive_valid(tmp_path):
    checks = adaptive_checks(tmp_path, GOOD, {"OPENAICOMPATIBLE_API_KEY": "x"})
    assert {c.status for c in checks.values()} == {doc.OK}


def test_doctor_adaptive_invalid_strategy_and_name(tmp_path):
    checks = adaptive_checks(
        tmp_path,
        {**GOOD, "strategy": "bogus", "attacker_model_name": ""},
        {"OPENAICOMPATIBLE_API_KEY": "x"},
    )
    assert checks["adaptive:strategy"].status == doc.BLOCKED
    assert checks["adaptive:attacker_model_name"].status == doc.BLOCKED


def test_doctor_adaptive_missing_key_needs_input_with_export_env_hint(tmp_path):
    checks = adaptive_checks(tmp_path, GOOD, {})
    check = checks["env:OPENAICOMPATIBLE_API_KEY"]
    assert check.status == doc.REVIEW and "export-env" in check.fix


def test_doctor_adaptive_off_adds_nothing(tmp_path):
    assert adaptive_checks(tmp_path, {**GOOD, "max_attempts": 0}, {}) == {}


def test_doctor_cli_run_yaml_reports_adaptive(home, tmp_path, profiles, monkeypatch):
    out = last_json(
        runner.invoke(
            app,
            custom(
                tmp_path,
                "--profiles-file",
                str(profiles),
                "--author-profile",
                "author",
                "--adaptive-attempts",
                "1",
            ),
        ).output  # fmt: skip
    )
    result = runner.invoke(app, ["doctor", "--run-yaml", out["run_yaml"], "--json"])
    names = {c["name"]: c for c in last_json(result.output)["checks"]}
    assert names["env:OPENAICOMPATIBLE_API_KEY"]["status"] == "needs_input"
    assert names["adaptive:strategy"]["status"] == "ok"
    assert KEY not in result.output


@pytest.mark.parametrize(
    "limit,expected",
    [
        (None, 2048),
        (512, 2048),
        (2048, 2048),
        (3000, 3000),
        (4096, 4096),
        (32768, 4096),
        (True, 2048),
    ],
)
def test_attacker_max_tokens_is_the_profile_limit_clamped(home, tmp_path, limit, expected):
    entry = {"base_url": f"{URL}/a", "model": "m", "api_key": KEY}
    if limit is not None:
        entry["context_window"] = 200000
        entry["max_completion_tokens"] = limit
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump({"a": entry}))
    result = runner.invoke(
        app,
        custom(tmp_path, "--profiles-file", str(path), "--author-profile", "a",
               "--adaptive-attempts", "2"),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    config = run_cfg(last_json(result.output))["garak"]["adaptive"]["attacker_model_config"]
    assert config == {"uri": f"{URL}/a", "max_tokens": expected}
