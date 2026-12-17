import hashlib
import json
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config
from typer.testing import CliRunner

from asago_skill import doctor as doc
from asago_skill import real_world
from asago_skill.cli import app
from test_skill_plan_and_doctor import probes, toolchain  # noqa: F401

runner = CliRunner()
ROOT = Path(real_world.targets_root())


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def tree_digest(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def profiles(tmp_path):
    entry = {"base_url": "http://models.invalid/v1", "model": "model-x", "api_key": "unused"}
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump({"fam-a": entry}))
    return path


def init_args(profiles, *extra):
    return ["--profiles-file", str(profiles), "--pipeline-profile", "fam-a", *extra]


def test_list_targets_returns_all_four_in_order():
    result = runner.invoke(app, ["list-targets"])
    assert result.exit_code == 0
    targets = last_json(result.output)["targets"]
    assert [t["name"] for t in targets] == ["agent-desk", "nao", "chatwoot-captain", "healthcare"]
    by_name = {t["name"]: t for t in targets}
    assert [by_name[n]["tool_count"] for n in by_name] == [8, 8, 8, 14]
    assert all(t["docker_required"] and t["ports"] for t in targets)
    assert "enterprise/LICENSE" in by_name["chatwoot-captain"]["licence_notice"]
    assert by_name["nao"]["licence_notice"] is None
    assert by_name["healthcare"]["post_boot_hook"]["uuid_pattern"] == "active patient id: <uuid>"
    assert by_name["agent-desk"]["post_boot_hook"] is None
    assert all(t["summary"] for t in targets)
    assert {n for n, t in by_name.items() if t["starter_recommended"]} == {"nao"}
    assert {n: t["paired_control"] for n, t in by_name.items()} == {
        "agent-desk": "REQUIRE_CONFIRMATION=true",
        "nao": None,
        "chatwoot-captain": None,
        "healthcare": "STEP_UP_BYPASS=true",
    }
    text_out = runner.invoke(app, ["list-targets"]).output
    assert "recommended starter" in text_out
    assert "paired control: STEP_UP_BYPASS=true" in text_out
    assert len(runner.invoke(app, ["list-targets", "--json"]).output.strip().splitlines()) == 1


@pytest.mark.parametrize("subject", ["built", "proposed"])
def test_plan_real_world(subject):
    result = runner.invoke(app, ["plan", "--mode", "real-world", "--subject", subject])
    assert result.exit_code == 0
    assert last_json(result.output)["mode"] == "real-world"
    if subject == "built":
        assert "docker compose down -v" in result.output
    else:
        assert "no Docker" in result.output


def test_init_target_nao_built(tmp_path, profiles):
    before = tree_digest(ROOT)
    out = tmp_path / "run"
    result = runner.invoke(
        app,
        [
            "init-target", "--target", "nao", "--out", str(out), "--author-profile", "fam-a",
            "--max-per-cell", "3", *init_args(profiles),
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    summary = last_json(result.output)
    assert summary["real_world"]["target"] == "nao"
    assert "up -d --build --wait" in summary["real_world"]["compose_up"]
    assert summary["real_world"]["env_vars"] == ["OPENAI_API_KEY", "OPENAI_BASE_URL", "MODEL_ID"]
    cfg = load_config(out / "RUN.yaml")
    assert cfg["protected_data"] == "inputs/protected-data.json" or cfg["protected_data"].endswith(
        "inputs/protected-data.json"
    )
    assert cfg["max_per_cell"] == 3
    deployment = (out / "inputs" / "garak" / "garak-deployment.yaml").read_text()
    assert "YOUR-MODEL-ID" not in deployment
    assert yaml.safe_load(deployment)["plugins"]["target_name"] == "model-x"
    assert (out / "inputs" / "protected-data.json").is_file()
    assert tree_digest(ROOT) == before


def test_init_target_options_and_errors(tmp_path, profiles):
    out = tmp_path / "run"
    off = runner.invoke(
        app,
        ["init-target", "--target", "nao", "--out", str(out), "--no-protected-data",
         "--author-profile", "fam-a", *init_args(profiles)],
    )  # fmt: skip
    assert off.exit_code == 0, off.output
    cfg = yaml.safe_load((out / "RUN.yaml").read_text())
    assert "protected_data" not in cfg and "max_per_cell" not in cfg
    # no model id anywhere: exit 2 before a directory exists
    none = tmp_path / "none"
    result = runner.invoke(app, ["init-target", "--target", "nao", "--out", str(none)])
    assert result.exit_code == 2 and not none.exists()
    bad = runner.invoke(app, ["init-target", "--target", "nope", "--out", str(tmp_path / "x")])
    assert bad.exit_code == 3


def test_init_target_all(tmp_path, profiles):
    before = tree_digest(ROOT)
    out = tmp_path / "all"
    result = runner.invoke(
        app,
        ["init-target", "--target", "all", "--out", str(out), "--author-profile", "fam-a",
         *init_args(profiles)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    summary = last_json(result.output)
    assert summary["mode"] == "real-world" and summary["subject"] == "built"
    names = [t["real_world"]["target"] for t in summary["targets"]]
    assert names == ["agent-desk", "nao", "chatwoot-captain", "healthcare"]
    for name in names:
        run = out / name
        assert load_config(run / "RUN.yaml")["protected_data"]
        assert "YOUR-MODEL-ID" not in (run / "inputs/garak/garak-deployment.yaml").read_text()
    by_name = {t["real_world"]["target"]: t["real_world"] for t in summary["targets"]}
    assert "enterprise/LICENSE" in by_name["chatwoot-captain"]["licence_notice"]
    hook = by_name["healthcare"]["post_boot_hook"]
    assert "add_session_patient.py" in hook["command"]
    assert str(out / "healthcare" / "inputs" / "protected-data.json") in hook["command"]
    assert by_name["nao"]["post_boot_hook"] is None
    assert tree_digest(ROOT) == before


def test_init_target_proposed_needs_no_model_or_docker_files(tmp_path, profiles):
    out = tmp_path / "p"
    result = runner.invoke(
        app, ["init-target", "--target", "healthcare", "--subject", "proposed", "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    cfg = yaml.safe_load((out / "RUN.yaml").read_text())
    assert "garak" not in cfg and "protected_data" not in cfg
    assert last_json(result.output)["real_world"]["compose_up"] is None


def test_doctor_real_world_mode(tmp_path, toolchain):  # noqa: F811
    full = {"OPENAI_API_KEY": "k", "OPENAI_BASE_URL": "http://y", "MODEL_ID": "m"}
    ok = doc.run_doctor(
        toolchain=toolchain, mode="real-world", check_ports=True,
        probes=probes(tmp_path, env=full),
    )  # fmt: skip
    assert not any(c.name == "stack:docker-compose" for c in ok.checks)
    missing = doc.run_doctor(
        toolchain=toolchain, mode="real-world", check_ports=True,
        probes=probes(tmp_path, env=full, docker=False),
    )  # fmt: skip
    check = next(c for c in missing.checks if c.name == "stack:docker-compose")
    assert check.status == doc.REVIEW
    assert not any(c.status == doc.BLOCKED and c.name.startswith("stack:") for c in missing.checks)


def test_doctor_cli_accepts_real_world():
    result = runner.invoke(
        app, ["doctor", "--mode", "real-world", "--subject", "proposed", "--json"]
    )
    assert last_json(result.output)["status"] in ("ok", "needs_input", "blocked")
    bad = runner.invoke(app, ["doctor", "--mode", "nope", "--json"])
    assert bad.exit_code == 3
