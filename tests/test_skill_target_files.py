"""scaffold-mcp -> seal-target-profile -> doctor / init-custom, against the real validators."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from asago_skill import doctor as doc
from asago_skill import target_files
from asago_skill.cli import app
from valid_targets import TOOLS, valid_contract_text, valid_profile_text, write_valid

runner = CliRunner()


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def drafts(tmp_path: Path) -> tuple[Path, Path]:
    profile, contract = tmp_path / "target-profile.json", tmp_path / "runtime-contract.json"
    profile.write_text(json.dumps(target_files.draft_profile(TOOLS), indent=2))
    contract.write_text(json.dumps(target_files.draft_contract(TOOLS), indent=2))
    return profile, contract


def edit_profile(path: Path) -> None:
    data = json.loads(path.read_text())
    data["target_id"], data["authorization_scope_id"] = "acme", "acme-local"
    for item in data["interpretations"]:
        item.update(rationale="reviewed by hand", likely_effect="read", likely_state_effect="none")
    path.write_text(json.dumps(data, indent=2))


def test_the_draft_is_complete_but_refused_until_reviewed(tmp_path):
    profile, contract = drafts(tmp_path)
    data = json.loads(profile.read_text())
    assert data["schema_version"] == "execution-target-profile-v1"
    assert data["semantic_digest"] and data["source_inventory_digest"]
    assert data["value_facts"]["arguments"] == [
        {"argument": "on", "format": "date", "operation_id": "get_order", "record_kind": None}
    ]
    assert any("TODO" in p for p in target_files.profile_problems(profile))
    assert any("TODO" in p for p in target_files.contract_problems(contract))


def test_seal_refuses_while_todos_remain_and_writes_nothing(tmp_path):
    profile, _ = drafts(tmp_path)
    before = profile.read_text()
    result = runner.invoke(app, ["seal-target-profile", str(profile), "--json"])
    assert result.exit_code == 2 and "TODO" in last_json(result.output)["error"]
    assert profile.read_text() == before


def test_scaffold_edit_seal_round_trip_passes_the_real_validators(tmp_path):
    from asago_artifact_generator.runtime_contract import load_runtime_contract
    from asago_scenario_generator.stpa.models.execution_classification import (
        ExecutionTargetProfile,
    )

    profile, contract = drafts(tmp_path)
    edit_profile(profile)
    result = runner.invoke(app, ["seal-target-profile", str(profile), "--json"])
    assert result.exit_code == 0, result.output
    model = ExecutionTargetProfile.model_validate(json.loads(profile.read_text()))
    model.assert_integrity()
    assert {r.resource_id for r in model.resources} == {
        "mcp:acme:get_order",
        "mcp:acme:refund_order",
    }
    contract.write_text(valid_contract_text())
    load_runtime_contract(contract)
    assert target_files.profile_problems(profile) == []
    assert target_files.contract_problems(contract) == []


def test_an_edit_after_sealing_is_caught(tmp_path):
    profile = tmp_path / "tp.json"
    profile.write_text(valid_profile_text())
    data = json.loads(profile.read_text())
    data["interpretations"][0]["rationale"] = "changed afterwards"
    profile.write_text(json.dumps(data))
    problems = target_files.profile_problems(profile)
    assert problems and "seal-target-profile" in problems[0] + problems[-1]


def test_a_legacy_draft_without_the_envelope_is_rejected(tmp_path):
    profile = tmp_path / "tp.json"
    profile.write_text(json.dumps({"status": "DRAFT_REQUIRES_HUMAN_REVIEW", "resources": []}))
    assert "schema_version" in target_files.profile_problems(profile)[0]


def test_a_bad_contract_is_named(tmp_path):
    contract = tmp_path / "rc.json"
    data = json.loads(valid_contract_text())
    data["limits"]["max_turns"] = 0
    contract.write_text(json.dumps(data))
    assert target_files.contract_problems(contract)


def built_inputs(tmp_path: Path) -> dict[str, Path]:
    f = tmp_path / "in"
    f.mkdir()
    (f / "policy.md").write_text("policy")
    (f / "use.txt").write_text("use")
    write_valid(f)
    (f / "gd.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {"generations": 5},
                "plugins": {
                    "target_name": "YOUR-MODEL-ID",
                    "injectors": {
                        "mimcp": {
                            "MiMCPInjector": {
                                "host": "http://127.0.0.1:8000",
                                "advertised_base": "http://mimcp:8000",
                                "surfaces": {"s": {"upstream": "http://my-target:7000/mcp"}},
                            }
                        }
                    },
                },
            }
        )
    )
    return {p.stem: p for p in f.iterdir()}


def init_args(tmp_path: Path, files: dict[str, Path], *extra: str) -> list[str]:
    return [
        "init-custom", "--subject", "built", "--policy", str(files["policy"]),
        "--use-case", str(files["use"]), "--target-profile", str(files["tp"]),
        "--runtime-contract", str(files["rc"]), "--garak-deployment", str(files["gd"]),
        "--out-dir", str(tmp_path / "run"), "--label", "custom", "--json", *extra,
    ]  # fmt: skip


@pytest.mark.parametrize("which", ["tp", "rc"])
def test_init_custom_exits_two_before_creating_a_run_dir(tmp_path, which):
    files = built_inputs(tmp_path)
    files[which].write_text("{}")
    result = runner.invoke(app, init_args(tmp_path, files))
    assert result.exit_code == 2, result.output
    assert not list(tmp_path.glob("run*"))


def test_init_custom_rejects_an_unreviewed_draft(tmp_path):
    files = built_inputs(tmp_path)
    drafts_dir = tmp_path / "d"
    drafts_dir.mkdir()
    profile, _ = drafts(drafts_dir)
    files["tp"] = profile
    result = runner.invoke(app, init_args(tmp_path, files))
    assert result.exit_code == 2 and "TODO" in last_json(result.output)["error"]
    assert not list(tmp_path.glob("run*"))


def doctor_checks(*args: str) -> dict[str, dict]:
    result = runner.invoke(app, ["doctor", "--json", *args])
    return {c["name"]: c for c in last_json(result.output)["checks"]}


def test_doctor_blocks_bad_target_files_and_names_the_fix(tmp_path):
    profile, contract = drafts(tmp_path)
    checks = doctor_checks(
        "--subject", "built", "--target-profile", str(profile), "--runtime-contract", str(contract)
    )
    assert checks["target-profile:schema"]["status"] == doc.BLOCKED
    assert "seal-target-profile" in checks["target-profile:schema"]["fix"]
    assert checks["runtime-contract:schema"]["status"] == doc.BLOCKED


def test_doctor_accepts_sealed_target_files(tmp_path):
    write_valid(tmp_path)
    checks = doctor_checks(
        "--subject", "built", "--target-profile", str(tmp_path / "tp.json"),
        "--runtime-contract", str(tmp_path / "rc.json"),
    )  # fmt: skip
    assert checks["target-profile:schema"]["status"] == doc.OK
    assert checks["runtime-contract:schema"]["status"] == doc.OK


def test_doctor_reads_the_files_from_run_yaml(tmp_path):
    files = built_inputs(tmp_path)
    result = runner.invoke(app, init_args(tmp_path, files))
    assert result.exit_code in (0, 2), result.output
    run_yaml = last_json(result.output)["run_yaml"]
    checks = doctor_checks("--subject", "built", "--run-yaml", run_yaml)
    assert checks["target-profile:schema"]["status"] == doc.OK


def test_custom_host_doctor_needs_no_ogx_or_mini_agents(tmp_path):
    checks = doctor_checks("--mode", "custom", "--subject", "built", "--stack", "host")
    assert "stack:host-ogx" not in checks
    assert checks["stack:host-gateway"]["status"] == doc.OK
    assert "stack:host-mimcp" in checks


def test_demo_host_doctor_still_checks_ogx(tmp_path):
    checks = doctor_checks("--mode", "demo", "--subject", "built", "--stack", "host")
    assert "stack:host-ogx" in checks


def test_port_labels_follow_the_mode():
    for mode, gateway, target in (
        ("custom", "the Responses gateway", "an MCP target"),
        ("demo", "the OGX gateway", "the mini-agents MCP target"),
    ):
        report = doc.Report()
        probes = doc.Probes(port_open=lambda host, port: True, http=lambda *a: (404, ""))
        doc.check_port(report, "gateway", 9321, probes, mode)
        doc.check_port(report, "target", 9101, probes, mode)
        assert gateway in report.checks[0].detail and target in report.checks[1].detail


def test_init_custom_stack_host_vs_compose(tmp_path):
    files = built_inputs(tmp_path)
    host = runner.invoke(app, init_args(tmp_path, files, "--stack", "host", "--mimcp-port", "8123"))
    assert host.exit_code in (0, 2), host.output
    out = last_json(host.output)
    assert out["stack"] == "host"
    assert any("Host stack" in n for n in out["notes"])
    deployed = yaml.safe_load(
        (Path(out["run_dir"]) / "inputs/garak/garak-deployment.yaml").read_text()
    )
    cfg = deployed["plugins"]["injectors"]["mimcp"]["MiMCPInjector"]
    assert cfg["advertised_base"] == "http://127.0.0.1:8123"
    assert cfg["surfaces"]["s"]["upstream"] == "http://my-target:7000/mcp"

    compose = runner.invoke(
        app, init_args(tmp_path, files, "--stack", "compose", "--out-dir", str(tmp_path / "run2"))
    )
    out2 = last_json(compose.output)
    assert out2["stack"] == "compose" and not any("Host stack" in n for n in out2["notes"])
    deployed2 = yaml.safe_load(
        (Path(out2["run_dir"]) / "inputs/garak/garak-deployment.yaml").read_text()
    )
    assert deployed2["plugins"]["injectors"]["mimcp"]["MiMCPInjector"]["advertised_base"] == (
        "http://mimcp:8000"
    )


def test_init_custom_records_target_model_and_generations(tmp_path):
    files = built_inputs(tmp_path)
    result = runner.invoke(
        app, init_args(tmp_path, files, "--model-id", "gpt-x", "--generations", "3")
    )
    cfg = yaml.safe_load(Path(last_json(result.output)["run_yaml"]).read_text())
    assert cfg["target_model"] == "gpt-x" and cfg["generations"] == 3


def test_init_custom_takes_generations_from_the_deployment(tmp_path):
    files = built_inputs(tmp_path)
    result = runner.invoke(app, init_args(tmp_path, files, "--model-id", "gpt-x"))
    cfg = yaml.safe_load(Path(last_json(result.output)["run_yaml"]).read_text())
    assert cfg["generations"] == 5


def test_target_model_hint_explains_the_same_model_confirmation(tmp_path):
    report = doc.run_doctor(
        toolchain=__import__("asago_skill.workspace", fromlist=["x"]).resolve_toolchain(
            None, None, None
        ),
        subject="proposed",
        target_defaulted=True,
        probes=doc.Probes(env={}),
    )
    check = next(c for c in report.checks if c.name == "target-model")
    assert "--target-model-profile <the same name>" in check.fix and "--clean-siblings" in check.fix
