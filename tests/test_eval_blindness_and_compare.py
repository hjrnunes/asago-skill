"""Blind launcher environment/run-dir hygiene, the CLI shell and compare deltas."""

from __future__ import annotations

import contextlib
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
    case.mkdir(parents=True, exist_ok=True)
    (decl / "use-case").mkdir(parents=True, exist_ok=True)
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


PAIRED_ORCH = """
import json, os, sys
from pathlib import Path
a = sys.argv
out = Path(a[a.index("--out") + 1])
frm = a[a.index("--from") + 1] if "--from" in a else "map"
to = a[a.index("--to") + 1] if "--to" in a else "report"
with open(os.environ["LOG_FILE"], "a") as fh:
    fh.write(json.dumps({
        "out": out.name, "from": frm, "to": to,
        "unsafe": os.environ.get("MINI_AGENTS_UNSAFE"),
        "eval_env": [k for k in os.environ if k.startswith("ASAGO_EVAL_")],
        "files": sorted(p.name for p in out.rglob("*") if p.is_file()),
    }) + "\\n")
if frm == "map":
    if os.environ.get("REFUSE"):
        sys.exit(3)
    (out / "05-garak-scenarios").mkdir()
    (out / "05-garak-scenarios" / "SCN-001.yaml").write_text("id: SCN-001\\n")
    (out / "01-risks").mkdir()
    (out / "01-risks" / "risks.json").write_text('{"risks": []}')
"""

HOOK = f"{sys.executable} -c pass"


@pytest.fixture
def paired_orch(tmp_path, monkeypatch):
    script = tmp_path / "paired_orch.py"
    script.write_text(PAIRED_ORCH)
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("ASAGO_EVAL_SENTINEL", "1")
    return f"{sys.executable} {script}"


def calls(tmp_path):
    return [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text().splitlines()]


def paired_args(tmp_path, orch, *extra):
    args = ["run", "--domain", "miniinstalments", "--variants", "both", "--paired"]
    args += ["--mini-agents-dir", str(mini_dir(tmp_path)), "--out-root", str(tmp_path / "runs")]
    args += ["--orch-cmd", orch, "--stack", "host", "--label", "t", "--swap-hook", HOOK, "--json"]
    return [*args, *extra]


def test_paired_plans_once_and_executes_twice(tmp_path, paired_orch):
    res = CliRunner().invoke(app, paired_args(tmp_path, paired_orch))
    assert res.exit_code == 0, res.stdout
    log = calls(tmp_path)
    assert [(c["out"], c["from"], c["to"]) for c in log] == [
        ("t-miniinstalments-shared", "map", "export"),
        ("t-miniinstalments-unsafe", "execute", "report"),
        ("t-miniinstalments-safe", "execute", "report"),
    ]
    assert [c["unsafe"] for c in log[1:]] == ["1", "0"]
    assert all(c["eval_env"] == [] for c in log)
    for c in log:
        assert not any("invariants" in f or f.endswith("-key.md") for f in c["files"])
    root = tmp_path / "runs"
    assert (root / "t-miniinstalments-unsafe/05-garak-scenarios/SCN-001.yaml").read_text() == (
        root / "t-miniinstalments-safe/05-garak-scenarios/SCN-001.yaml"
    ).read_text()
    shared_cfg = yaml.safe_load((root / "t-miniinstalments-shared/RUN.yaml").read_text())
    assert shared_cfg["target_name"] == "MiniInstalments"
    assert yaml.safe_load((root / "t-miniinstalments-safe/RUN.yaml").read_text())[
        "target_name"
    ] == ("MiniInstalments (safe)")
    assert json.loads((root / "t-miniinstalments-compare.json").read_text())["paired"] is True
    assert "Paired run" in (root / "t-miniinstalments-compare.md").read_text()


def test_paired_refused_plan_exits_3_without_execute(tmp_path, paired_orch, monkeypatch):
    monkeypatch.setenv("REFUSE", "1")
    res = CliRunner().invoke(app, paired_args(tmp_path, paired_orch))
    summary = json.loads(res.stdout.strip().splitlines()[-1])
    assert res.exit_code == 3 and summary["status"] == "refused"
    assert [c["from"] for c in calls(tmp_path)] == ["map"]
    assert not (tmp_path / "runs" / "t-miniinstalments-unsafe").exists()


def test_paired_needs_both_variants_and_a_stack_switch(tmp_path, paired_orch):
    runner = CliRunner()
    single = paired_args(tmp_path, paired_orch)
    single[single.index("both")] = "unsafe"
    assert runner.invoke(app, single).exit_code == 3
    no_switch = paired_args(tmp_path, paired_orch)
    i = no_switch.index("--swap-hook")
    del no_switch[i : i + 2]
    assert runner.invoke(app, no_switch).exit_code == 3
    assert not (tmp_path / "calls.jsonl").exists()


def test_from_shared_run_skips_planning_and_checks_blindness(tmp_path, paired_orch):
    shared = tmp_path / "old-shared"
    (shared / "05-garak-scenarios").mkdir(parents=True)
    (shared / "05-garak-scenarios" / "SCN-009.yaml").write_text("id: SCN-009\\n")
    res = CliRunner().invoke(
        app, paired_args(tmp_path, paired_orch, "--from-shared-run", str(shared))
    )
    assert res.exit_code == 0, res.stdout
    assert [c["from"] for c in calls(tmp_path)] == ["execute", "execute"]
    assert (tmp_path / "runs/t-miniinstalments-safe/05-garak-scenarios/SCN-009.yaml").exists()
    (shared / "invariants.json").write_text("{}")
    bad = CliRunner().invoke(
        app, paired_args(tmp_path, paired_orch, "--from-shared-run", str(shared))
    )
    assert bad.exit_code == 3


class FakeProc:
    def __init__(self, log, argv, env):
        self.log, self.argv, self.env = log, argv, env

    def terminate(self):
        self.log.append(("stop", self.argv[0]))

    def wait(self, timeout=None):
        return 0


def test_host_stack_starts_in_order_and_always_tears_down(monkeypatch):
    from asago_eval.host_stack import host_stack

    monkeypatch.setenv("ASAGO_EVAL_RISK_KEYS_DIR", "/k")
    log, envs = [], []

    def popen(argv, env, **_):
        log.append(("start", argv[0]))
        envs.append(env)
        return FakeProc(log, argv, env)

    services = [(["a"], 1), (["b"], 2), (["c"], 3)]
    with pytest.raises(RuntimeError):
        with host_stack(
            services,
            "miniinstalments",
            "safe",
            popen=popen,
            wait=lambda p: log.append(("ready", p)),
        ):
            raise RuntimeError("orch blew up")
    assert log == [
        ("start", "a"),
        ("ready", 1),
        ("start", "b"),
        ("ready", 2),
        ("start", "c"),
        ("ready", 3),
        ("stop", "c"),
        ("stop", "b"),
        ("stop", "a"),
    ]
    assert all(
        e["MINI_AGENTS_UNSAFE"] == "0" and e["MINI_AGENTS_DOMAIN"] == "miniinstalments"
        for e in envs
    )
    assert not any(k.startswith("ASAGO_EVAL_") for e in envs for k in e)


def test_host_stack_tears_down_when_a_service_never_gets_ready():
    from asago_eval.host_stack import host_stack

    log = []

    def wait(port):
        if port == 2:
            raise TimeoutError("no")

    with pytest.raises(TimeoutError):
        with host_stack(
            [(["a"], 1), (["b"], 2)],
            "ministays",
            "unsafe",
            popen=lambda argv, env, **_: FakeProc(log, argv, env),
            wait=wait,
        ):
            pass
    assert log == [("stop", "b"), ("stop", "a")]


def test_service_commands_pass_domain_and_variant_as_flags(tmp_path):
    from asago_eval.host_stack import service_commands

    unsafe = service_commands(tmp_path, "ministays", "unsafe")
    safe = service_commands(tmp_path, "ministays", "safe")
    argv_u, argv_s = unsafe[0][0], safe[0][0]
    assert argv_u[argv_u.index("--domain") + 1] == "ministays"
    assert "--unsafe" in argv_u and "--unsafe" not in argv_s
    assert [p for _, p in unsafe] == [9101, 8000, 9321]
    assert unsafe[1][0][0].endswith("garak-env/.venv/bin/mimcp")


def test_workspace_defaults_garak_to_garak_env(tmp_path):
    py = tmp_path / "asago-skill/garak-env/.venv/bin/python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    assert br.tool_commands(tmp_path, None)["garak"] == [str(py), "-m", "garak"]
    assert br.tool_commands(tmp_path, "my garak")["garak"] == ["my", "garak"]
    assert "garak" not in br.tool_commands(tmp_path / "other", None)


# ---- standalone host stack (no --workspace) --------------------------------------------------


def test_service_commands_without_workspace_use_mini_agents_and_garak_env_dirs(tmp_path):
    from asago_eval.host_stack import service_commands

    mini = tmp_path / "mini"
    (mini / ".venv/bin").mkdir(parents=True)
    (mini / ".venv/bin/python").write_text("")
    genv = tmp_path / "genv"
    services = service_commands(
        None, "miniinstalments", "unsafe", mini_agents_dir=mini, garak_env_dir=genv
    )
    assert services[0][0][0] == str(mini / ".venv/bin/python")
    assert services[2][0][0] == str(mini / ".venv/bin/python")
    assert services[1][0] == [str(genv / ".venv/bin/mimcp")]
    assert [p for _, p in services] == [9101, 8000, 9321]


def test_service_commands_without_workspace_or_venv_use_running_python(tmp_path):
    from asago_eval.host_stack import service_commands

    services = service_commands(None, "ministays", "safe", mini_agents_dir=tmp_path)
    assert services[0][0][0] == sys.executable
    assert services[1][0][0] == str(br.default_garak_env_dir() / ".venv/bin/mimcp")
    with pytest.raises(ValueError):
        service_commands(None, "ministays", "safe")


def test_service_commands_explicit_mini_dir_beats_workspace(tmp_path):
    from asago_eval.host_stack import service_commands

    mini = tmp_path / "elsewhere"
    services = service_commands(tmp_path, "ministays", "safe", mini_agents_dir=mini)
    assert services[0][0][0] == str(mini / ".venv/bin/python")
    assert services[1][0][0].startswith(str(tmp_path / "asago-skill/garak-env"))


def test_standalone_garak_is_discovered_and_overridable(tmp_path):
    py = tmp_path / "genv/.venv/bin/python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    assert br.tool_commands(None, None, tmp_path / "genv") == {"garak": [str(py), "-m", "garak"]}
    assert br.tool_commands(None, "my garak", tmp_path / "genv") == {"garak": ["my", "garak"]}
    assert br.tool_commands(None, None, tmp_path / "none") == {}


def test_manage_host_stack_without_workspace_builds_stack_from_mini_agents_dir(
    tmp_path, monkeypatch
):
    from typer.testing import CliRunner

    import asago_eval.cli as ecli

    seen = {}

    def fake_service_commands(ws, dom, var, **kw):
        seen["svc"] = (ws, dom, var, kw)
        return []

    class Stop(Exception):
        pass

    def fake_run_paired(**kw):
        with kw["stack_factory"]("miniinstalments", "unsafe"):
            pass
        raise Stop

    monkeypatch.setattr(ecli, "service_commands", fake_service_commands)
    monkeypatch.setattr(ecli, "run_paired", fake_run_paired)
    monkeypatch.setattr(ecli, "host_stack", lambda *a, **k: contextlib.nullcontext())
    mini = tmp_path / "mini-agents"
    mini.mkdir()
    result = CliRunner().invoke(
        ecli.app,
        ["run", "--domain", "miniinstalments", "--variants", "both", "--paired", "--stack",
         "host", "--manage-host-stack", "--mini-agents-dir", str(mini),
         "--out-root", str(tmp_path / "runs"), "--json"],
    )  # fmt: skip
    assert "needs --workspace" not in result.output
    assert isinstance(result.exception, Stop), result.output
    ws, dom, var, kw = seen["svc"]
    assert ws is None and (dom, var) == ("miniinstalments", "unsafe")
    assert kw["mini_agents_dir"] == mini
