import json
import os
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from asago_skill import doctor as doc
from asago_skill import plan
from asago_skill.cli import app
from asago_skill.workspace import Toolchain, repo_root, resolve_garak

runner = CliRunner()
CANARY = "canary-value-0123456789abcdef"


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


@pytest.mark.parametrize("mode", plan.MODES)
@pytest.mark.parametrize("subject", plan.SUBJECTS)
def test_plan_is_deterministic_and_complete(mode, subject):
    first = plan.render_plan(mode, subject)
    assert first == plan.render_plan(mode, subject)
    assert f"ASAGO PLAN ({mode} / {subject})" in first
    assert "Ground rules" in first
    assert "report.html embeds unredacted policy text" in first
    for stage in ("map:", "analyse:", "generate:", "report:"):
        assert stage in first
    if subject == "proposed":
        assert "author, export and execute are not attempted" in first
        assert "execute: run Garak" not in first
    else:
        assert "execute: run Garak" in first


def test_every_plan_differs():
    texts = {plan.render_plan(m, s) for m in plan.MODES for s in plan.SUBJECTS}
    assert len(texts) == len(plan.MODES) * len(plan.SUBJECTS)


@pytest.mark.parametrize("mode,subject", [("demo", "built"), ("custom", "proposed")])
def test_plan_cli_prints_text_then_json(mode, subject):
    result = runner.invoke(app, ["plan", "--mode", mode, "--subject", subject])
    assert result.exit_code == 0
    assert last_json(result.output)["mode"] == mode
    only = runner.invoke(app, ["plan", "--mode", mode, "--subject", subject, "--json"])
    assert len(only.output.strip().splitlines()) == 1


def test_plan_cli_rejects_bad_subject():
    result = runner.invoke(app, ["plan", "--mode", "demo", "--subject", "nope"])
    assert result.exit_code == 3
    assert last_json(result.output)["status"] == "blocked"


@pytest.fixture
def toolchain(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    commands = {}
    for key, name in doc.BINARIES.items():
        path = bindir / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        commands[key] = [str(path)]
    orch = bindir / "asago-orch"
    orch.write_text("#!/bin/sh\n")
    orch.chmod(0o755)
    commands["garak"] = [str(bindir / "python"), "-m", "garak"]
    nexus = tmp_path / "ai_atlas_nexus"
    nexus.mkdir()
    return Toolchain(commands, str(orch), "standalone", str(nexus))


def probes(tmp_path, env=None, docker=True, ports=(), plugins=None, http=None):
    plugins = (
        plugins
        if plugins is not None
        else {"MidojoProbe": True, "MiMCPInjector": True, "MidojoDetector": True}
    )

    def run(argv):
        if argv[:2] == ["docker", "compose"]:
            return 0, "v2"
        return 0, json.dumps(plugins)

    return doc.Probes(
        env=env or {},
        which=lambda name: f"/usr/bin/{name}" if (docker or name != "docker") else None,
        port_open=lambda host, port: port in ports,
        http=http or (lambda *_a: None),
        run=run,
        home=tmp_path / "home",
    )


FULL_ENV = {
    "POLICY_MAPPER_BASE_URL": "http://x",
    "POLICY_MAPPER_MODEL": "m",
    "POLICY_MAPPER_API_KEY": CANARY,
    "OPENAI_API_KEY": CANARY,
    "OPENAI_BASE_URL": "http://y",
    "MODEL_ID": "m",
}


def test_proposed_passes_when_everything_is_present(tmp_path, toolchain):
    approved = tmp_path / "approved.toml"
    approved.write_text('families = ["fam"]\n')
    (tmp_path / "bin" / "python").write_text("")
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="proposed",
        approved_profiles=str(approved),
        probes=probes(tmp_path, FULL_ENV),
    )
    assert report.exit_code == 0, report.to_dict()
    names = {c.name for c in report.checks}
    assert not any(n.startswith(("garak", "stack", "port")) for n in names)


def test_missing_binary_blocks(tmp_path, toolchain):
    toolchain.commands["stpa"] = [str(tmp_path / "missing" / "asago-stpa")]
    report = doc.run_doctor(
        toolchain=toolchain, subject="proposed", probes=probes(tmp_path, FULL_ENV)
    )
    assert report.exit_code == 3
    blocked = [c.name for c in report.checks if c.status == doc.BLOCKED]
    assert blocked == ["binary:asago-stpa"]


def test_unset_env_and_missing_profiles_need_input_not_block(tmp_path, toolchain):
    report = doc.run_doctor(toolchain=toolchain, subject="proposed", probes=probes(tmp_path, {}))
    assert report.exit_code == 2
    by_name = {c.name: c for c in report.checks}
    assert by_name["env:POLICY_MAPPER_MODEL"].detail == "unset"
    assert by_name["approved-profiles"].status == doc.REVIEW
    assert "never write it silently" in by_name["approved-profiles"].fix


def test_approved_profiles_lookup_order(tmp_path):
    home = tmp_path / "home"
    p = doc.Probes(env={"ASAGO_STPA_APPROVED_PROFILES": "/env/file.toml"}, home=home)
    assert doc.approved_profiles_path(None, p) == Path("/env/file.toml")
    assert doc.approved_profiles_path("/flag.toml", p) == Path("/flag.toml")
    assert doc.approved_profiles_path(None, doc.Probes(env={}, home=home)) == (
        home / ".config" / "asago-stpa" / "approved-profiles.toml"
    )


def test_profiles_file_must_be_readable(tmp_path, toolchain):
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="proposed",
        profiles_file=str(tmp_path / "nope.yaml"),
        probes=probes(tmp_path, FULL_ENV),
    )
    assert report.exit_code == 3
    assert any(c.name == "profiles-file" and c.status == doc.BLOCKED for c in report.checks)


def test_built_blocks_on_missing_garak_plugins(tmp_path, toolchain):
    (tmp_path / "bin" / "python").write_text("")
    (tmp_path / "bin" / "python").chmod(0o755)
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="built",
        stack="compose",
        probes=probes(tmp_path, FULL_ENV, plugins={"MidojoProbe": True}),
    )
    blocked = {c.name for c in report.checks if c.status == doc.BLOCKED}
    assert blocked >= {"garak-plugin:MiMCPInjector", "garak-plugin:MidojoDetector"}
    assert "garak-plugin:MidojoProbe" not in blocked
    assert report.exit_code == 3


def test_stack_auto_follows_docker(tmp_path):
    assert doc.choose_stack("auto", probes(tmp_path, docker=True)) == "compose"
    assert doc.choose_stack("auto", probes(tmp_path, docker=False)) == "host"
    assert doc.choose_stack("host", probes(tmp_path, docker=True)) == "host"


def test_host_stack_checks_ogx_mimcp_and_ports(tmp_path, toolchain):
    mini = tmp_path / "mini-agents"
    (mini / ".venv" / "bin").mkdir(parents=True)
    (mini / ".venv" / "bin" / "ogx").write_text("")
    garak_env = tmp_path / "garak-env"
    (garak_env / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / "bin" / "python").write_text("")
    (tmp_path / "bin" / "python").chmod(0o755)
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="built",
        stack="auto",
        mode="demo",
        mini_agents=mini,
        garak_env=garak_env,
        check_ports=True,
        probes=probes(
            tmp_path,
            FULL_ENV,
            docker=False,
            ports=(9321,),
            http=lambda m, p, path, body, h: (
                200,
                '{"version": "1"}' if "version" in path else '{"status": "OK"}',
            ),
        ),
    )
    by_name = {c.name: c for c in report.checks}
    assert by_name["stack:mode"].detail == "host"
    assert by_name["stack:host-ogx"].status == doc.OK
    assert by_name["stack:host-mimcp"].status == doc.OK  # falls back to a mimcp on PATH
    assert by_name["port:9321:gateway"].status == doc.OK
    assert by_name["port:8000:mimcp"].status == doc.REVIEW
    assert "stack:docker" not in by_name


def test_compose_stack_checks_docker(tmp_path, toolchain):
    (tmp_path / "bin" / "python").write_text("")
    (tmp_path / "bin" / "python").chmod(0o755)
    report = doc.run_doctor(
        toolchain=toolchain, subject="built", stack="compose", probes=probes(tmp_path, FULL_ENV)
    )
    by_name = {c.name: c for c in report.checks}
    assert by_name["stack:compose"].status == doc.OK
    assert "stack:host-ogx" not in by_name


def test_secret_values_never_appear(tmp_path, toolchain, monkeypatch):
    for key, value in FULL_ENV.items():
        monkeypatch.setenv(key, value)
    report = doc.run_doctor(
        toolchain=toolchain, subject="built", stack="compose", probes=probes(tmp_path, FULL_ENV)
    )
    blob = json.dumps(report.to_dict())
    assert CANARY not in blob
    assert "env:OPENAI_API_KEY" in blob
    result = runner.invoke(app, ["doctor", "--subject", "proposed"])
    assert CANARY not in result.output
    assert re.search(r"env:POLICY_MAPPER_API_KEY", result.output)


def test_doctor_cli_json_exit_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in doc.ENV_MAP + doc.ENV_STACK:
        monkeypatch.delenv(key, raising=False)
    result = runner.invoke(app, ["doctor", "--subject", "proposed", "--json"])
    data = last_json(result.output)
    assert data["exit_code"] == result.exit_code
    assert result.exit_code in (2, 3)
    assert os.linesep.join(result.output.strip().splitlines()) == result.output.strip()
    assert len(result.output.strip().splitlines()) == 1


def approved_file(tmp_path, families):
    path = tmp_path / "approved.toml"
    path.write_text("families = [" + ", ".join(f'"{x}"' for x in families) + "]\n")
    return path


def test_profile_must_be_a_listed_family(tmp_path, toolchain):
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text(
        "fam-a-65k: {model: m, base_url: u, context_window: 65536, max_completion_tokens: 8192, "
        "api_key: " + CANARY + "}\n"
    )
    approved = approved_file(tmp_path, ["other"])
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="proposed",
        approved_profiles=str(approved),
        profiles_file=str(profiles),
        stpa_profile="fam-a-65k",
        probes=probes(tmp_path, FULL_ENV),
    )
    by_name = {c.name: c for c in report.checks}
    assert report.exit_code == 2
    assert by_name["stpa-profile-approved"].status == doc.REVIEW
    assert "other" in by_name["stpa-profile-approved"].detail
    assert CANARY not in json.dumps(report.to_dict())
    approved_file(tmp_path, ["fam-a"])
    ok = doc.run_doctor(
        toolchain=toolchain,
        subject="proposed",
        approved_profiles=str(approved),
        profiles_file=str(profiles),
        stpa_profile="fam-a-65k",
        probes=probes(tmp_path, FULL_ENV),
    )
    assert ok.exit_code == 0, ok.to_dict()


def test_family_rule_matches_asago_stpa():
    assert doc.family_approved("fam", ["fam"])
    assert doc.family_approved("fam-65k", ["fam"])
    assert not doc.family_approved("famous", ["fam"])


def test_profile_without_profiles_file_needs_input(tmp_path, toolchain):
    report = doc.run_doctor(
        toolchain=toolchain,
        subject="proposed",
        approved_profiles=str(approved_file(tmp_path, ["fam"])),
        stpa_profile="fam",
        probes=probes(tmp_path, FULL_ENV),
    )
    assert report.exit_code == 2
    assert any(c.name == "stpa-profile" and c.status == doc.REVIEW for c in report.checks)


def test_doctor_run_yaml_supplies_commands_and_profile_args(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text("fam-a: {model: m, base_url: u, api_key: " + CANARY + "}\n")
    approved = approved_file(tmp_path, ["other"])
    run_yaml = tmp_path / "RUN.yaml"
    run_yaml.write_text(
        "commands:\n  garak: [/nonexistent/venv/python, -m, garak]\n"
        "args:\n  analyse: [--profile, fam-a, --profiles, profiles.yaml,"
        " --approved-profiles, approved.toml]\n"
    )
    result = runner.invoke(
        app, ["doctor", "--subject", "built", "--run-yaml", str(run_yaml), "--json"]
    )
    data = last_json(result.output)
    by_name = {c["name"]: c for c in data["checks"]}
    assert by_name["binary:garak"]["detail"].startswith("/nonexistent/venv/python")
    assert by_name["binary:garak"]["status"] == "blocked"
    assert by_name["approved-profiles"]["detail"] == str(approved)
    assert by_name["stpa-profile-approved"]["status"] == "needs_input"
    assert by_name["stpa-profile"]["status"] == "ok"
    assert CANARY not in result.output
    override = runner.invoke(
        app,
        ["doctor", "--subject", "built", "--run-yaml", str(run_yaml), "--garak-cmd", "py -m garak",
         "--json"],
    )  # fmt: skip
    detail = {c["name"]: c for c in last_json(override.output)["checks"]}["binary:garak"]["detail"]
    assert "nonexistent" not in detail


def test_garak_defaults_to_the_repo_garak_env_without_an_override(tmp_path):
    env_python = repo_root() / "garak-env" / ".venv" / "bin" / "python"
    if not env_python.exists():
        pytest.skip("garak-env is not synced")
    empty_workspace = tmp_path / "ws"  # no garak/.venv here, so the fallback applies
    cmd, _ = resolve_garak(empty_workspace, None, None)
    assert cmd == [str(env_python), "-m", "garak"]
    cmd, _ = resolve_garak(None, None, None)
    assert cmd == [str(env_python), "-m", "garak"]
    assert resolve_garak(None, "py -m garak", None)[0] == ["py", "-m", "garak"]


def test_garak_env_provides_all_three_plugins():
    env_python = repo_root() / "garak-env" / ".venv" / "bin" / "python"
    if not env_python.exists():
        pytest.skip("garak-env is not synced")
    code, out = doc._run([str(env_python), "-c", doc.PLUGIN_SCRIPT])
    assert code == 0 and json.loads(out.strip().splitlines()[-1]) == {
        "MidojoProbe": True,
        "MiMCPInjector": True,
        "MidojoDetector": True,
    }
