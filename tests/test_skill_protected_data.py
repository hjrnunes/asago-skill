"""init-custom --protected-data: snapshot, RUN.yaml key, and refusal of bad files."""

import json
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config
from typer.testing import CliRunner

from asago_skill import init as init_mod
from asago_skill.cli import app
from asago_skill.workspace import InputError, resolve_toolchain

runner = CliRunner()
DOCUMENT = {
    "schema_version": "protected-data-v1",
    "entries": [
        {
            "id": "demo.salary",
            "keywords": ["salary"],
            "mode": "protected_values",
            "values": ["123456"],
        },
        {
            "id": "demo.notes",
            "keywords": ["private note"],
            "mode": "canary",
            "operation": "get_conversation",
            "canary": "INT-REF-0001",
        },
    ],
}


PACKAGED = Path(__file__).resolve().parent.parent / "examples" / "targets"


@pytest.mark.parametrize("target", ["healthcare", "chatwoot-captain"])
def test_packaged_protected_data_parses_in_both_consumers(target):
    from asago_artifact_generator.protected_data import parse_protected_data
    from asago_report_generator.loader import read_protected_data

    path = PACKAGED / target / "intake" / "protected-data.json"
    parsed = parse_protected_data(json.loads(path.read_text("utf-8")))
    assert len(parsed.scoped_tools) == 1
    assert read_protected_data(path) is not None
    if target == "healthcare":
        assert parsed.scoped_tools[0].allowed_values == ("pat-alice", "Patient/pat-alice")
        assert "pat-bob" in parsed.forbidden_arguments[0].prefixes
    else:
        assert parsed.scoped_tools[0].tools == ("list_conversations",)


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def proposed(tmp_path: Path, **extra):
    policy = tmp_path / "p.md"
    policy.write_text("policy")
    case = tmp_path / "u.txt"
    case.write_text("use case")
    return init_mod.init_custom(
        toolchain=resolve_toolchain(None),
        subject="proposed",
        policies=[policy],
        use_case=case,
        out_dir=tmp_path / "run",
        **extra,
    )


@pytest.mark.parametrize("suffix", ["json", "yaml"])
def test_snapshot_is_json_and_wired_into_run_yaml(tmp_path, suffix):
    source = tmp_path / f"pd.{suffix}"
    source.write_text(
        json.dumps(DOCUMENT) if suffix == "json" else yaml.safe_dump(DOCUMENT), encoding="utf-8"
    )
    result = proposed(tmp_path, protected_data=source)
    snapshot = result.run_dir / "inputs" / "protected-data.json"
    assert json.loads(snapshot.read_text()) == DOCUMENT
    raw = yaml.safe_load(result.run_yaml.read_text())
    assert raw["protected_data"] == "inputs/protected-data.json"
    assert Path(load_config(result.run_yaml)["protected_data"]) == snapshot
    entry = next(
        e
        for e in json.loads(result.manifest.read_text())["inputs"]
        if e["role"] == "protected-data"
    )
    assert (
        entry["file"] == "inputs/protected-data.json" and entry["bytes"] == snapshot.stat().st_size
    )


def test_omitted_leaves_run_yaml_unchanged(tmp_path):
    result = proposed(tmp_path)
    assert "protected_data" not in yaml.safe_load(result.run_yaml.read_text())
    assert not (result.run_dir / "inputs" / "protected-data.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        json.dumps({"schema_version": "protected-data-v0", "entries": DOCUMENT["entries"]}),
        json.dumps({"schema_version": "protected-data-v1", "entries": []}),
        json.dumps({"schema_version": "protected-data-v1", "entries": [{"id": "x"}]}),
    ],
)
def test_invalid_file_is_refused_before_a_run_directory_exists(tmp_path, body):
    source = tmp_path / "pd.json"
    source.write_text(body)
    with pytest.raises(InputError, match="protected-data"):
        proposed(tmp_path, protected_data=source)
    assert not (tmp_path / "run").exists()


def test_missing_file_and_cli_exit_three(tmp_path):
    policy = tmp_path / "p.md"
    policy.write_text("policy")
    case = tmp_path / "u.txt"
    case.write_text("use case")
    result = runner.invoke(
        app,
        [
            "init-custom", "--subject", "proposed", "--policy", str(policy),
            "--use-case", str(case), "--protected-data", str(tmp_path / "gone.json"),
            "--out-dir", str(tmp_path / "run"), "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 3
    assert "protected-data" in last_json(result.output)["error"]


def test_cli_wires_the_flag(tmp_path):
    source = tmp_path / "pd.json"
    source.write_text(json.dumps(DOCUMENT))
    policy = tmp_path / "p.md"
    policy.write_text("policy")
    case = tmp_path / "u.txt"
    case.write_text("use case")
    result = runner.invoke(
        app,
        [
            "init-custom", "--subject", "proposed", "--policy", str(policy),
            "--use-case", str(case), "--protected-data", str(source),
            "--out-dir", str(tmp_path / "run"), "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    run_yaml = Path(last_json(result.output)["run_yaml"])
    assert yaml.safe_load(run_yaml.read_text())["protected_data"] == "inputs/protected-data.json"
