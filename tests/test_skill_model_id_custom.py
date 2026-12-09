"""init-custom --model-id on a built target without --target-model-profile, then doctor."""

import json
from pathlib import Path

import pytest
import yaml

from test_skill_profiles import (
    app,
    custom_args,
    last_json,
    runner,
    write_profiles,
)
from test_skill_profiles import home as home  # noqa: F401

pytestmark = pytest.mark.usefixtures("home")


def init(tmp_path, *flags):
    pf = write_profiles(tmp_path / "profiles.yaml")
    result = runner.invoke(
        app,
        custom_args(
            tmp_path, "built", "--pipeline-profile", "fam-a", "--profiles-file", str(pf), *flags
        ),
    )
    assert result.exit_code in (0, 2), result.output
    return last_json(result.output)


def test_model_id_lands_in_deployment_and_run_yaml(tmp_path):
    out = init(tmp_path, "--model-id", "ext-model")
    cfg = yaml.safe_load(Path(out["run_yaml"]).read_text())
    deployment = yaml.safe_load(
        (Path(out["run_yaml"]).parent / cfg["garak"]["deployment"]).read_text()
    )
    assert deployment["plugins"]["target_name"] == "ext-model"
    assert cfg["target_model"] == "ext-model"
    assert cfg["model_assignments"]["target_defaulted_to_pipeline"] is False
    assert cfg["model_assignments"]["target"] is None
    assert out["models"]["target"] == "ext-model"
    assert not any("share one model" in w for w in out["warnings"])


def test_without_model_id_the_target_defaults_to_the_pipeline(tmp_path):
    out = init(tmp_path)
    assert out["model_assignments"]["target_defaulted_to_pipeline"] is True
    assert any("share one model" in w for w in out["warnings"])


def test_doctor_run_yaml_does_not_look_up_the_model_id_as_a_profile(tmp_path):
    out = init(tmp_path, "--model-id", "ext-model")
    result = runner.invoke(
        app,
        [
            "doctor",
            "--mode",
            "custom",
            "--subject",
            "built",
            "--run-yaml",
            out["run_yaml"],
            "--json",
        ],
    )
    checks = {c["name"]: c for c in json.loads(result.output.strip().splitlines()[-1])["checks"]}
    assert "profile:target" not in checks
    assert "target-model" not in checks
    assert "ext-model" not in json.dumps([c for c in checks.values() if "profile" in c["name"]])
