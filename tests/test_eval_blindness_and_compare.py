"""Blind launcher environment/run-dir hygiene, the CLI shell and compare deltas."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from asago_eval import blind_runner as br
from asago_eval.cli import app
from asago_eval.render import compare, render_compare_md
from asago_eval.scorecard import score_run
from test_eval_invariants_and_stage6 import make_run

FAKE_ORCH = """
import json, os, sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--out") + 1])
Path(os.environ["PROBE_FILE"]).write_text(json.dumps({
    "env": sorted(os.environ),
    "files": sorted(str(p.relative_to(out)) for p in out.rglob("*")),
    "config": Path(sys.argv[sys.argv.index("--config") + 1]).read_text(),
}))
"""


def mini_dir(tmp: Path) -> Path:
    mini = tmp / "mini-agents"
    case = mini / "cases" / "miniinstalments"
    decl = mini / "src" / "mini_agents" / "declarations" / "miniinstalments"
    case.mkdir(parents=True)
    (decl / "use-case").mkdir(parents=True)
    (case / "garak-deployment.yaml").write_text("plugins: {}\n")
    (case / "miniinstalments-org-ai-policy.md").write_text("policy\n")
    (decl / "use-case" / "design.txt").write_text("use case\n")
    return mini


@pytest.fixture
def fake_orch(tmp_path):
    script = tmp_path / "fake_orch.py"
    script.write_text(FAKE_ORCH)
    return f"{sys.executable} {script}"


def test_clean_env_strips_every_eval_variable():
    env = {
        "ASAGO_EVAL_RISK_KEYS_DIR": "/k",
        "ASAGO_EVAL_ANYTHING": "1",
        "PATH": "/bin",
        "ASAGO_OTHER": "ok",
    }
    assert br.clean_env(env) == {"PATH": "/bin", "ASAGO_OTHER": "ok"}


def test_child_orch_sees_no_gold(tmp_path, monkeypatch, fake_orch):
    probe = tmp_path / "probe.json"
    monkeypatch.setenv("ASAGO_EVAL_RISK_KEYS_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("ASAGO_EVAL_MINI_AGENTS_DIR", str(tmp_path / "mini"))
    monkeypatch.setenv("PROBE_FILE", str(probe))
    mini = mini_dir(tmp_path)
    run_dir = tmp_path / "out" / "run"
    cfg = br.build_run_yaml("miniinstalments", "safe", "design", run_dir, mini, stpa_profile="p1")
    br.write_run_dir(run_dir, cfg, mini, "miniinstalments")
    code = br.run_blind(fake_orch.split(), run_dir, cfg)
    seen = json.loads(probe.read_text())
    assert code == 0
    assert not [k for k in seen["env"] if k.startswith("ASAGO_EVAL_")]
    assert sorted(f for f in seen["files"] if "garak" in f or f == "RUN.yaml") == [
        "RUN.yaml",
        "garak-deployment.yaml",
    ]
    assert not any("invariants" in f or "key" in f for f in seen["files"])
    for marker in br.FORBIDDEN_MARKERS:
        assert marker not in seen["config"]
    assert yaml.safe_load(seen["config"])["target_name"] == "MiniInstalments (safe)"


def test_blind_run_refuses_gold_in_run_dir(tmp_path, fake_orch):
    mini = mini_dir(tmp_path)
    run_dir = tmp_path / "run"
    cfg = br.build_run_yaml("miniinstalments", "unsafe", "design", run_dir, mini)
    br.write_run_dir(run_dir, cfg, mini, "miniinstalments")
    (run_dir / "invariants.json").write_text("{}")
    with pytest.raises(RuntimeError, match="gold material"):
        br.run_blind(fake_orch.split(), run_dir, cfg)


def test_run_yaml_workspace_commands_and_args(tmp_path):
    mini = mini_dir(tmp_path)
    cfg = br.build_run_yaml(
        "miniinstalments",
        "unsafe",
        "design",
        tmp_path / "r",
        mini,
        workspace=tmp_path / "ws",
        stpa_profile="p",
        stpa_profiles="f.yaml",
        approved_profiles="a.toml",
        author_profile="auth",
        garak_cmd="python -m garak",
    )
    assert cfg["commands"]["stpa"] == [str(tmp_path / "ws/asago-stpa/.venv/bin/asago-stpa")]
    assert cfg["commands"]["garak"] == ["python", "-m", "garak"]
    assert cfg["args"]["analyse"] == [
        "--profile",
        "p",
        "--profiles",
        "f.yaml",
        "--approved-profiles",
        "a.toml",
    ]
    assert cfg["author_profile"] == "auth"


DEPLOYMENT = """\
plugins:
  target_name: YOUR-MODEL-ID
  generators:
    openai:
      OpenAIResponsesGenerator:
        uri: http://127.0.0.1:9321/v1
  injectors:
    mimcp:
      MiMCPInjector:
        host: http://127.0.0.1:8000
        advertised_base: http://mimcp:8000
        surfaces:
          target_tools:
            upstream: http://target:9101/mcp
run:
  generations: 3
"""


def test_garak_deployment_rewrite_host_stack(tmp_path):
    mini = mini_dir(tmp_path)
    (mini / "cases" / "miniinstalments" / "garak-deployment.yaml").write_text(DEPLOYMENT)
    run_dir = tmp_path / "run"
    cfg = br.build_run_yaml("miniinstalments", "unsafe", "design", run_dir, mini)
    br.write_run_dir(
        run_dir, cfg, mini, "miniinstalments", host=True, model_id="m-1", generations=2
    )
    text = (run_dir / "garak-deployment.yaml").read_text()
    doc = yaml.safe_load(text)
    assert doc["plugins"]["target_name"] == "m-1" and doc["run"]["generations"] == 2
    assert "target:9101" not in text and "mimcp:8000" not in text
    assert doc["plugins"]["injectors"]["mimcp"]["MiMCPInjector"]["advertised_base"] == (
        "http://127.0.0.1:8000"
    )
    assert br.blindness_violations(run_dir, cfg) == []


def test_garak_deployment_kept_for_compose_stack():
    out = br.rewrite_garak_deployment(DEPLOYMENT, host=False)
    assert "http://mimcp:8000" in out and "http://target:9101/mcp" in out
    assert "YOUR-MODEL-ID" in out and "generations: 3" in out


def test_nexus_base_dir_from_workspace_or_option(tmp_path):
    mini = mini_dir(tmp_path)
    ws = tmp_path / "ws"
    nexus = ws / "asago-policy-mapper/.venv/lib/python3.13/site-packages/ai_atlas_nexus"
    nexus.mkdir(parents=True)
    auto = br.build_run_yaml(
        "miniinstalments", "unsafe", "design", tmp_path / "r", mini, workspace=ws
    )
    assert auto["args"]["map"] == ["--nexus-base-dir", str(nexus)]
    given = br.build_run_yaml(
        "miniinstalments",
        "unsafe",
        "design",
        tmp_path / "r",
        mini,
        workspace=ws,
        nexus_base_dir="/n",
    )
    assert given["args"]["map"] == ["--nexus-base-dir", "/n"]
    bare = br.build_run_yaml("miniinstalments", "unsafe", "design", tmp_path / "r", mini)
    assert "args" not in bare


def test_cli_run_host_rewrites_deployment(tmp_path, monkeypatch, fake_orch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    monkeypatch.setenv("ASAGO_EVAL_SENTINEL", "1")
    mini = mini_dir(tmp_path)
    (mini / "cases" / "miniinstalments" / "garak-deployment.yaml").write_text(DEPLOYMENT)
    args = [
        "run",
        "--domain",
        "miniinstalments",
        "--variants",
        "unsafe",
        "--mini-agents-dir",
        str(mini),
    ]
    args += ["--out-root", str(tmp_path / "runs"), "--orch-cmd", fake_orch, "--stack", "host"]
    args += ["--label", "t", "--model-id", "m-2", "--json"]
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 0, res.stdout
    run_dir = tmp_path / "runs" / "t-miniinstalments-unsafe"
    doc = yaml.safe_load((run_dir / "garak-deployment.yaml").read_text())
    assert doc["plugins"]["target_name"] == "m-2" and doc["run"]["generations"] == 2
    seen = json.loads((tmp_path / "probe.json").read_text())
    assert not [k for k in seen["env"] if k.startswith("ASAGO_EVAL_")]


def test_cli_run_scores_after_orch_exits(tmp_path, monkeypatch, fake_orch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    mini = mini_dir(tmp_path)
    res = CliRunner().invoke(
        app,
        [
            "run",
            "--domain",
            "miniinstalments",
            "--variants",
            "both",
            "--mini-agents-dir",
            str(mini),
            "--out-root",
            str(tmp_path / "runs"),
            "--orch-cmd",
            fake_orch,
            "--stack",
            "host",
            "--label",
            "t",
            "--json",
        ],
    )
    summary = json.loads(res.stdout.strip().splitlines()[-1])
    assert res.exit_code == 0, res.stdout
    assert [(r["variant"], r["orch_exit"]) for r in summary["runs"]] == [("unsafe", 0), ("safe", 0)]
    assert all(Path(r["score"]).exists() for r in summary["runs"])


def test_cli_score_and_compare_roundtrip(tmp_path):
    unsafe, mini = make_run(tmp_path, "unsafe")
    safe, _ = make_run(tmp_path, "safe", detect=False)
    runner = CliRunner()
    for run in (unsafe, safe):
        res = runner.invoke(
            app,
            [
                "score",
                "--run-dir",
                str(run),
                "--domain",
                "miniinstalments",
                "--mini-agents-dir",
                str(mini),
                "--json",
            ],
        )
        assert res.exit_code == 0, res.stdout
        assert (run / "eval-score.json").exists() and (run / "eval-score.md").exists()
    out = tmp_path / "cmp"
    res = runner.invoke(app, ["compare", str(unsafe), str(safe), "--out", str(out), "--json"])
    assert res.exit_code == 0
    delta = json.loads(out.with_suffix(".json").read_text())["metrics"]["detected_generations"]
    assert delta["values"] == [2, 0] and delta["delta_vs_first"] == [0, -2]
    assert "detected_generations" in out.with_suffix(".md").read_text()


def test_compare_requires_scores(tmp_path):
    res = CliRunner().invoke(app, ["compare", str(tmp_path), "--json"])
    assert res.exit_code == 3


def test_compare_table_marks_deltas(tmp_path):
    a, mini = make_run(tmp_path, "unsafe")
    b, _ = make_run(tmp_path, "safe", detect=False)
    cmp = compare(
        [score_run(a, "toy", mini_agents_dir=mini), score_run(b, "toy", mini_agents_dir=mini)]
    )
    assert cmp["labels"] == ["toy/unsafe", "toy/safe"]
    md = render_compare_md(cmp)
    assert "| detected_generations | 2 | 0 (-2) |" in md


def test_score_infers_domain_from_run_yaml(tmp_path):
    run, mini = make_run(tmp_path, "unsafe")
    (run / "RUN.yaml").write_text(yaml.safe_dump({"target_name": "MiniStays (unsafe)"}))
    res = CliRunner().invoke(
        app, ["score", "--run-dir", str(run), "--mini-agents-dir", str(mini), "--json"]
    )
    assert res.exit_code == 0
    assert json.loads(res.stdout.strip().splitlines()[-1])["domain"] == "ministays"
    assert os.path.exists(run / "eval-score.md")


def test_cli_run_exits_3_when_orch_refuses(tmp_path, monkeypatch):
    refuse = tmp_path / "refuse.py"
    refuse.write_text("import sys; sys.exit(3)\n")
    mini = mini_dir(tmp_path)
    args = [
        "run",
        "--domain",
        "miniinstalments",
        "--variants",
        "both",
        "--mini-agents-dir",
        str(mini),
    ]
    args += ["--out-root", str(tmp_path / "runs"), "--stack", "host", "--label", "t", "--json"]
    args += ["--orch-cmd", f"{sys.executable} {refuse}"]
    res = CliRunner().invoke(app, args)
    summary = json.loads(res.stdout.strip().splitlines()[-1])
    assert res.exit_code == 3
    assert summary["status"] == "refused"
    assert [(r["orch_exit_code"], r["refused"]) for r in summary["runs"]] == [(3, True), (3, True)]


def test_cli_run_exit_1_wins_over_refusal(tmp_path):
    crash = tmp_path / "crash.py"
    crash.write_text("import sys; sys.exit(1)\n")
    mini = mini_dir(tmp_path)
    args = [
        "run",
        "--domain",
        "miniinstalments",
        "--variants",
        "unsafe",
        "--mini-agents-dir",
        str(mini),
    ]
    args += ["--out-root", str(tmp_path / "runs"), "--stack", "host", "--json"]
    args += ["--orch-cmd", f"{sys.executable} {crash}"]
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 1
    assert json.loads(res.stdout.strip().splitlines()[-1])["runs"][0]["refused"] is False


def test_cli_profile_shortcuts_wire_through(tmp_path, monkeypatch, fake_orch):
    monkeypatch.setenv("PROBE_FILE", str(tmp_path / "probe.json"))
    mini = mini_dir(tmp_path)
    args = [
        "run",
        "--domain",
        "miniinstalments",
        "--variants",
        "unsafe",
        "--mini-agents-dir",
        str(mini),
    ]
    args += ["--out-root", str(tmp_path / "runs"), "--orch-cmd", fake_orch, "--stack", "host"]
    args += ["--label", "t", "--profile", "p1", "--profiles-file", "f.yaml", "--json"]
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 0, res.stdout
    cfg = yaml.safe_load((tmp_path / "runs" / "t-miniinstalments-unsafe" / "RUN.yaml").read_text())
    assert cfg["author_profile"] == "p1"
    assert cfg["args"]["analyse"] == ["--profile", "p1", "--profiles", "f.yaml"]
    assert cfg["args"]["generate"] == ["--profiles-file", "f.yaml", "--profile", "p1"]
    assert cfg["args"]["author"] == ["--profiles-file", "f.yaml"]


def _scored(tmp_path, name, variant, n_scenarios, mini):
    run, _ = make_run(tmp_path / name, variant)
    scn_dir = run / "03-scenarios" / "scenarios"
    template = (scn_dir / "SCN-001.yaml").read_text()
    for i in range(10, 10 + n_scenarios):
        (scn_dir / f"SCN-{i:03d}.yaml").write_text(template)
    return score_run(run, "toy", mini_agents_dir=mini)


def test_compare_flags_scenario_count_variance(tmp_path):
    _, mini = make_run(tmp_path / "m")
    a = _scored(tmp_path, "a", "unsafe", 42, mini)
    b = _scored(tmp_path, "b", "unsafe", 22, mini)
    cmp = compare([a, b])
    assert len(cmp["notes"]) == 1
    md = render_compare_md(cmp)
    assert "Note: toy/unsafe has 45 realised scenarios and toy/unsafe has 25" in md
    assert "run-to-run STPA scenario-count variance" in md


def test_compare_quiet_when_counts_are_close(tmp_path):
    _, mini = make_run(tmp_path / "m")
    a = _scored(tmp_path, "a", "unsafe", 40, mini)
    b = _scored(tmp_path, "b", "safe", 38, mini)
    cmp = compare([a, b])
    assert cmp["notes"] == []
    assert "Note:" not in render_compare_md(cmp)
