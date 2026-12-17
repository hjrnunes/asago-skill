"""Model discovery, profile writing and per-job model selection."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config
from typer.testing import CliRunner

from asago_eval.cli import app as eval_app
from asago_skill import profiles as prof
from asago_skill.cli import app
from asago_skill.workspace import resolve_toolchain
from valid_targets import valid_contract_text, valid_profile_text

runner = CliRunner()
SECRETS = {
    "OPENAI_API_KEY": "canary-val-openai-0001",
    "OPENROUTER_API_KEY": "canary-val-router-0002",
    "ANTHROPIC_API_KEY": "canary-val-anthropic-0003",
    "POLICY_MAPPER_API_KEY": "canary-val-mapper-0004",
    "MY_KEY": "canary-val-mine-0005",
}
FILE_SECRETS = ("canary-val-file-0006", "canary-val-header-0007", "canary-val-token-0008")
FIELDS_JSON = (
    Path(__file__).resolve().parents[2]
    / "asago-scenario-generator/data/contracts/model-profile/model-profile-v1/fields.json"
)


def last_json(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in (
        "XDG_CONFIG_HOME",
        "ASAGO_STPA_APPROVED_PROFILES",
        "OPENAI_BASE_URL",
        "POLICY_MAPPER_BASE_URL",
        "POLICY_MAPPER_MODEL",
        "MODEL_ID",
        *SECRETS,
    ):
        monkeypatch.delenv(var, raising=False)
    return h


def write_profiles(path: Path, **extra) -> Path:
    def entry(model, key=FILE_SECRETS[0]):
        return {
            "base_url": f"https://{model}.models.invalid/v1",
            "model": model,
            "api_key": key,
            "headers": {"X-Token": FILE_SECRETS[1]},
            **extra,
        }

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                "fam-a": entry("model-a"),
                "fam-b-big": entry("model-b"),
                "other": entry("model-o"),
                "nokey": {"base_url": "http://x.invalid/v1", "model": "m", "api_key": "unused"},
            }
        )
    )
    return path


def approved(path: Path, families) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("families = " + json.dumps(families) + "\n")
    return path


# ---- contract -------------------------------------------------------------------------------


@pytest.mark.skipif(not FIELDS_JSON.is_file(), reason="no producer checkout")
def test_known_fields_cover_the_shared_contract():
    shared = {f["name"] for f in json.loads(FIELDS_JSON.read_text())["fields"]}
    assert shared <= prof.ALLOWED_FIELDS
    assert set(prof.REQUIRED_FIELDS) == {
        f["name"]
        for f in json.loads(FIELDS_JSON.read_text())["fields"]
        if "producer" in f["required_by"]
    }


@pytest.mark.skipif(not FIELDS_JSON.is_file(), reason="no producer checkout")
def test_validator_agrees_with_the_shared_valid_and_invalid_examples():
    for field in json.loads(FIELDS_JSON.read_text())["fields"]:
        base = {"base_url": "https://h.invalid/v1", "model": "m", "api_key": "k"}
        for value in field["valid"]:
            assert prof.profile_problems({**base, field["name"]: value}) == [], field["name"]
        for value in field["invalid"]:
            assert prof.profile_problems({**base, field["name"]: value}), (field["name"], value)


def test_problems_name_fields_never_values():
    problems = prof.profile_problems(
        {"base_url": "x", "model": " ", "api_key": 5, "bogus": "SECRET"}
    )
    assert "unknown field: bogus" in problems and "invalid field: model" in problems
    assert "SECRET" not in " ".join(problems)


# ---- discover-models ------------------------------------------------------------------------


def test_discover_lists_profiles_env_and_harness_files_without_secrets(home, monkeypatch):
    for var, value in SECRETS.items():
        monkeypatch.setenv(var, value)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://user:pw-canary@gw.invalid/v1?token=q-canary")
    monkeypatch.setenv("POLICY_MAPPER_MODEL", "mapper-model")
    write_profiles(home / ".config/asago/profiles.yaml")
    approved(home / ".config/asago-stpa/approved-profiles.toml", ["fam-a", "fam-b"])
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text(
        'model = "gpt-codex"\nmodel_provider = "acme"\n'
        '[model_providers.acme]\nbase_url = "https://acme.invalid/v1"\nenv_key = "MY_KEY"\n'
        f'experimental_bearer_token = "{FILE_SECRETS[2]}"\n'
    )
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text(
        json.dumps(
            {
                "model": "claude-x",
                "env": {
                    "ANTHROPIC_BASE_URL": "https://claude-gw.invalid",
                    "ANTHROPIC_AUTH_TOKEN": FILE_SECRETS[2],
                    "OTHER": FILE_SECRETS[0],
                },
            }
        )
    )
    (home / ".config/opencode").mkdir(parents=True)
    (home / ".config/opencode/opencode.json").write_text(
        json.dumps(
            {
                "model": "acme/oc-model",
                "provider": {
                    "acme": {
                        "options": {"baseURL": "https://oc.invalid/v1", "apiKey": FILE_SECRETS[1]},
                        "models": {"oc-model": {}},
                    }
                },
            }
        )
    )
    result = runner.invoke(app, ["discover-models", "--probe-local"])
    assert result.exit_code == 0, result.output
    everything = result.output + result.stderr if result.stderr_bytes else result.output
    for secret in (*SECRETS.values(), *FILE_SECRETS, "pw-canary", "q-canary"):
        assert secret not in everything
    data = last_json(result.output)
    profiles = {p["name"]: p for p in data["existing_profiles"]}
    assert profiles["fam-a"]["family_approved"] is True
    assert profiles["fam-b-big"]["family_approved"] is True
    assert profiles["other"]["family_approved"] is False
    assert profiles["fam-a"]["has_api_key"] is True and profiles["nokey"]["has_api_key"] is False
    assert profiles["fam-a"]["model"] == "model-a"
    assert set(profiles["fam-a"]) >= {"source_file", "base_url", "context_window"}
    assert data["has_ready_profile"] is True and data["ready"] is True
    by = {(c["source"], c["provider"]): c for c in data["harness_candidates"]}
    assert by[("env", "openai")]["base_url"] == "https://gw.invalid/v1"
    assert by[("env", "openai")]["api_key_env"] == "OPENAI_API_KEY"
    assert by[("env", "policy-mapper")]["model"] == "mapper-model"
    assert by[("env", "openrouter")]["base_url"] == "https://openrouter.ai/api/v1"
    assert "OpenAI-compatible" in by[("env", "anthropic")]["note"]
    assert by[("codex", "acme")]["api_key_env"] == "MY_KEY" and by[("codex", "acme")]["key_present"]
    assert by[("claude-code", "anthropic")]["base_url"] == "https://claude-gw.invalid"
    assert by[("opencode", "acme")]["model"] == "oc-model"
    assert ("env", "gemini") not in by


def test_discover_dedupes_files_and_reports_not_ready_without_approval(home, tmp_path):
    shared = write_profiles(home / ".config/asago/profiles.yaml")
    result = runner.invoke(
        app, ["discover-models", "--profiles-file", str(shared), "--json", "--approved-profiles",
              str(tmp_path / "missing.toml")],
    )  # fmt: skip
    data = last_json(result.output)
    assert data["profile_files_checked"].count(str(shared.resolve())) == 1
    assert len([p for p in data["existing_profiles"] if p["name"] == "fam-a"]) == 1
    assert data["has_ready_profile"] is False
    assert data["approved_profiles"]["exists"] is False
    assert all(p["family_approved"] is None for p in data["existing_profiles"])


def test_discover_ignores_unparseable_harness_files(home):
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text("not = [valid")
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text("{nope")
    data = last_json(runner.invoke(app, ["discover-models", "--json"]).output)
    assert data["harness_candidates"] == [] and data["existing_profiles"] == []


def test_probe_local_uses_the_injected_fetcher_and_a_short_timeout():
    seen = []

    def fetch(url, timeout):
        seen.append((url, timeout))
        if ":11434" in url:
            return {"data": [{"id": "llama3"}, {"id": "qwen"}]}
        return None

    found = prof.local_candidates(fetch)
    assert [u for u, _ in seen] == [
        "http://127.0.0.1:11434/v1/models",
        "http://127.0.0.1:8000/v1/models",
    ]
    assert all(t < 1 for _, t in seen)
    assert len(found) == 1 and found[0]["models"] == ["llama3", "qwen"]
    assert found[0]["api_key_mode"] == "unused"


# ---- configure-profile ----------------------------------------------------------------------


def configure(*extra, key="MY_KEY"):
    base = ["configure-profile", "--name", "fam-new-65k", "--base-url", "https://h.invalid/v1"]
    base += ["--model", "model-n", "--json"]
    return runner.invoke(app, [*base, *(["--api-key-env", key] if key else []), *extra])


def test_configure_writes_private_files_and_prints_no_secret(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    result = configure("--context-window", "128000", "--max-completion-tokens", "16384")
    assert result.exit_code == 0, result.output
    assert SECRETS["MY_KEY"] not in result.output
    out = last_json(result.output)
    assert out["api_key_source"] == "env:MY_KEY" and out["approved_family"] is None
    path = home / ".config/asago/profiles.yaml"
    assert out["profiles_file"] == str(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE((home / ".config/asago").stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["profiles.yaml"]
    entry = yaml.safe_load(path.read_text())["fam-new-65k"]
    assert entry["api_key"] == SECRETS["MY_KEY"] and entry["context_window"] == 128000
    assert prof.profile_problems(entry) == []
    try:
        from asago_stpa.acquire.llm import load_profile
    except ImportError:
        return
    loaded = load_profile(path, "fam-new-65k")
    assert loaded.model == "model-n" and loaded.max_completion_tokens == 16384


def test_configure_no_api_key_writes_unused(home):
    result = configure("--no-api-key", key=None)
    assert result.exit_code == 0, result.output
    assert last_json(result.output)["api_key_source"] == "unused"
    entry = yaml.safe_load((home / ".config/asago/profiles.yaml").read_text())["fam-new-65k"]
    assert entry["api_key"] == "unused"


@pytest.mark.parametrize("args", [[], ["--no-api-key"]])
def test_configure_needs_exactly_one_key_source(home, monkeypatch, args):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    both = configure(*args, key="MY_KEY") if args else configure(key=None)
    assert both.exit_code == 3
    assert not (home / ".config/asago/profiles.yaml").exists()


def test_configure_refuses_unset_or_blank_env_var(home, monkeypatch):
    assert configure().exit_code == 3
    monkeypatch.setenv("MY_KEY", "   ")
    assert configure().exit_code == 3


def test_configure_has_no_literal_key_flag(home):
    result = runner.invoke(
        app, ["configure-profile", "--name", "a", "--base-url", "https://h.invalid", "--model",
              "m", "--api-key", "sk-literal"],
    )  # fmt: skip
    assert result.exit_code == 2
    assert "sk-literal" not in result.output


def test_configure_refuses_overwrite_and_keeps_other_profiles(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    path = write_profiles(home / ".config/asago/profiles.yaml")
    assert configure().exit_code == 0
    assert configure().exit_code == 3
    assert configure("--overwrite").exit_code == 0
    data = yaml.safe_load(path.read_text())
    assert {"fam-a", "fam-b-big", "other", "nokey", "fam-new-65k"} == set(data)
    assert data["fam-a"]["api_key"] == FILE_SECRETS[0]


def test_configure_refuses_a_profiles_wrapper_and_leaves_the_file(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    path = home / "p.yaml"
    text = yaml.safe_dump({"profiles": {"old": {"model": "m"}}})
    path.write_text(text)
    result = configure("--profiles-file", str(path))
    assert result.exit_code == 3
    assert "top-level" in last_json(result.output)["error"]
    assert path.read_text() == text


@pytest.mark.parametrize(
    "bad",
    [
        ["--base-url", "ftp://h.invalid"],
        ["--base-url", "https://user:pw@h.invalid/v1"],
        ["--context-window", "0"],
        ["--max-completion-tokens", "-5"],
        ["--model", "  "],
        ["--name", "bad name"],
    ],
)
def test_configure_validates_before_writing(home, monkeypatch, bad):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    flags = {"--name": "fam-x", "--base-url": "https://h.invalid/v1", "--model": "m"}
    flags |= dict(zip(bad[::2], bad[1::2], strict=True))
    args = ["configure-profile", "--api-key-env", "MY_KEY", "--json"]
    result = runner.invoke(app, args + [x for kv in flags.items() for x in kv])
    assert result.exit_code in (2, 3), result.output
    assert not (home / ".config/asago/profiles.yaml").exists()
    assert SECRETS["MY_KEY"] not in result.output


def test_approve_family_bare_derives_prefix_and_keeps_existing(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    toml = approved(home / ".config/asago-stpa/approved-profiles.toml", ["keep-me"])
    result = configure("--approve-family")
    assert result.exit_code == 0, result.output
    out = last_json(result.output)
    assert out["approved_family"] == "fam" and out["approved_profiles"] == str(toml)
    import tomllib

    assert tomllib.loads(toml.read_text())["families"] == ["keep-me", "fam"]
    assert configure("--overwrite", "--approve-family").exit_code == 0
    assert tomllib.loads(toml.read_text())["families"] == ["keep-me", "fam"]


def test_approve_family_bare_before_another_flag_and_explicit_forms(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    toml = home / "ap.toml"
    toml.write_text('families = ["a"]\ntwo_step = ["a"]\n')
    r = configure("--approve-family", "--approved-profiles", str(toml))
    assert last_json(r.output)["approved_family"] == "fam"
    r = configure("--overwrite", "--approve-family", "fam-new", "--approved-profiles", str(toml))
    assert last_json(r.output)["approved_family"] == "fam-new"
    r = configure("--overwrite", "--approve-family=fam-new-65k", "--approved-profiles", str(toml))
    assert last_json(r.output)["approved_family"] == "fam-new-65k"
    import tomllib

    data = tomllib.loads(toml.read_text())
    assert data["families"] == ["a", "fam", "fam-new", "fam-new-65k"] and data["two_step"] == ["a"]
    assert stat.S_IMODE(toml.stat().st_mode) == 0o600
    nope = configure(
        "--overwrite", "--approve-family", "unrelated", "--approved-profiles", str(toml)
    )
    assert nope.exit_code == 3


def test_approved_file_is_readable_by_asago_stpa_when_installed(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    assert configure("--approve-family").exit_code == 0
    try:
        from asago_stpa.acquire.approval import load_families
    except ImportError:
        pytest.skip("asago-stpa is not installed")
    assert load_families(home / ".config/asago-stpa/approved-profiles.toml") == ("fam",)


def test_malformed_approved_file_is_left_alone(home, monkeypatch):
    monkeypatch.setenv("MY_KEY", SECRETS["MY_KEY"])
    toml = home / "ap.toml"
    toml.write_text("families = [oops")
    r = configure("--approve-family", "--approved-profiles", str(toml))
    assert r.exit_code == 3 and toml.read_text() == "families = [oops"


# ---- per-job selection in init --------------------------------------------------------------


def custom_args(tmp_path, subject, *model_flags):
    f = tmp_path / "in"
    f.mkdir(exist_ok=True)
    for name, body in {
        "policy.md": "policy",
        "use.txt": "use case",
        "tp.json": valid_profile_text(),
        "rc.json": valid_contract_text(),
        "gd.yaml": yaml.safe_dump({"plugins": {"target_name": "YOUR-MODEL-ID"}}),
    }.items():
        (f / name).write_text(body)
    args = ["init-custom", "--subject", subject, "--policy", str(f / "policy.md"), "--use-case",
            str(f / "use.txt"), "--out-dir", str(tmp_path / "run"), "--json"]  # fmt: skip
    if subject == "built":
        args += ["--target-profile", str(f / "tp.json"), "--runtime-contract", str(f / "rc.json"),
                 "--garak-deployment", str(f / "gd.yaml")]  # fmt: skip
    return [*args, *model_flags]


def run_cfg(out: dict) -> dict:
    return yaml.safe_load(Path(out["run_yaml"]).read_text())


def test_init_custom_per_stage_profiles_and_target_model(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    result = runner.invoke(
        app,
        custom_args(tmp_path, "built", "--pipeline-profile", "fam-a", "--stpa-profile", "fam-b-big",
                    "--map-profile", "other", "--generate-profile", "nokey",
                    "--target-model-profile", "other", "--profiles-file", str(pf)),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert FILE_SECRETS[0] not in result.output and FILE_SECRETS[1] not in result.output
    out = last_json(result.output)
    assert out["model_assignments"] == {
        "map": "other",
        "analyse": "fam-b-big",
        "generate": "nokey",
        "author": "fam-a",
        "target": "other",
        "target_defaulted_to_pipeline": False,
    }
    assert out["models"] == {
        "map": "model-o",
        "analyse": "model-b",
        "generate": "m",
        "author": "model-a",
        "target": "model-o",
    }
    cfg = load_config(Path(out["run_yaml"]))
    assert cfg["args"]["analyse"][:2] == ["--profile", "fam-b-big"]
    assert cfg["args"]["generate"][:2] == ["--profile", "nokey"]
    assert cfg["author_profile"] == "fam-a"
    assert cfg["model_assignments"] == out["model_assignments"]
    deployment = yaml.safe_load(Path(cfg["garak"]["deployment"]).read_text())
    assert deployment["plugins"]["target_name"] == "model-o"
    assert set(out["env_exports"]) == {"map", "target"}
    assert "export-env" in out["env_exports"]["map"] and "--for map" in out["env_exports"]["map"]
    assert "other" in out["env_exports"]["map"] and "--for target" in out["env_exports"]["target"]
    assert any("differs from the pipeline" in n for n in out["notes"])


def test_init_custom_target_defaults_to_the_pipeline_model(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    out = last_json(
        runner.invoke(
            app, custom_args(tmp_path, "built", "--profile", "fam-a", "--profiles-file", str(pf))
        ).output
    )
    assert out["model_assignments"]["target_defaulted_to_pipeline"] is True
    assert out["model_assignments"]["target"] == "fam-a"
    assert out["models"]["target"] == "model-a"
    assert all(
        out["model_assignments"][j] == "fam-a" for j in ("map", "analyse", "generate", "author")
    )
    assert not any("differs" in n for n in out["notes"])
    cfg = load_config(Path(out["run_yaml"]))
    assert cfg["args"]["analyse"][:2] == ["--profile", "fam-a"]
    assert cfg["args"]["generate"][:2] == ["--profile", "fam-a"]


def test_explicit_model_id_beats_the_target_profile(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    out = last_json(
        runner.invoke(
            app,
            custom_args(
                tmp_path,
                "built",
                "--profile",
                "fam-a",
                "--profiles-file",
                str(pf),
                "--model-id",
                "explicit-model",
                "--target-model-profile",
                "other",
            ),
        ).output  # fmt: skip
    )
    assert out["models"]["target"] == "explicit-model"
    assert out["model_assignments"]["target_defaulted_to_pipeline"] is False
    cfg = load_config(Path(out["run_yaml"]))
    deployment = yaml.safe_load(Path(cfg["garak"]["deployment"]).read_text())
    assert deployment["plugins"]["target_name"] == "explicit-model"


def test_proposed_has_no_target_model(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    out = last_json(
        runner.invoke(
            app,
            custom_args(
                tmp_path, "proposed", "--pipeline-profile", "fam-a", "--profiles-file", str(pf)
            ),
        ).output
    )
    assert out["model_assignments"]["target"] is None
    assert out["model_assignments"]["target_defaulted_to_pipeline"] is False
    assert "target" not in out["env_exports"] and "map" in out["env_exports"]


def test_unknown_or_unfiled_profile_exits_2_before_writing(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    r = runner.invoke(
        app, custom_args(tmp_path, "proposed", "--map-profile", "ghost", "--profiles-file", str(pf))
    )
    assert r.exit_code == 2 and not (tmp_path / "run").exists()
    r = runner.invoke(app, custom_args(tmp_path, "built", "--target-model-profile", "fam-a"))
    assert r.exit_code == 2


def test_export_command_loads_the_profile_without_echo(tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    cmd = prof.export_command(pf, "fam-a", "map")
    script = f'{cmd}\nenv | grep -c "^POLICY_MAPPER_" ; echo "$POLICY_MAPPER_MODEL"'
    import subprocess

    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True,
                          env={"PATH": os.environ["PATH"]})  # fmt: skip
    assert done.stdout.split() == ["3", "model-a"]
    assert FILE_SECRETS[0] not in cmd


# ---- doctor ---------------------------------------------------------------------------------


def doctor(*args):
    return last_json(
        runner.invoke(app, ["doctor", "--subject", "proposed", *args, "--json"]).output
    )


def test_doctor_checks_every_job_profile_and_the_analyse_family(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    ap = approved(tmp_path / "ap.toml", ["fam-a"])
    data = doctor("--profiles-file", str(pf), "--approved-profiles", str(ap),
                  "--pipeline-profile", "fam-a", "--stpa-profile", "other",
                  "--map-profile", "ghost", "--author-profile", "nokey",
                  "--target-model-profile", "fam-b-big")  # fmt: skip
    checks = {c["name"]: c for c in data["checks"]}
    assert checks["stpa-profile-approved"]["status"] == "needs_input"
    assert checks["profile:map"]["status"] == "needs_input"
    assert checks["profile:generate"]["status"] == "ok"
    assert checks["profile:author"]["status"] == "ok"
    assert checks["profile:target"]["status"] == "ok"
    assert FILE_SECRETS[0] not in json.dumps(data)


def test_doctor_run_yaml_reads_job_profiles(home, tmp_path):
    pf = write_profiles(tmp_path / "profiles.yaml")
    ap = approved(tmp_path / "approved.toml", ["fam-a"])
    r = runner.invoke(
        app, custom_args(tmp_path, "built", "--profile", "fam-a", "--map-profile", "ghost",
                         "--profiles-file", str(pf), "--approved-profiles", str(ap)),
    )  # fmt: skip
    assert r.exit_code == 2, r.output  # unknown map profile
    r = runner.invoke(
        app, custom_args(tmp_path, "built", "--profile", "fam-a", "--stpa-profile", "other",
                         "--target-model-profile", "nokey", "--profiles-file", str(pf),
                         "--approved-profiles", str(ap)),
    )  # fmt: skip
    run_yaml = Path(last_json(r.output)["run_yaml"])
    data = doctor("--run-yaml", str(run_yaml))
    checks = {c["name"]: c for c in data["checks"]}
    assert checks["stpa-profile-approved"]["status"] == "needs_input"
    assert {
        k: checks[k]["status"]
        for k in ("profile:map", "profile:generate", "profile:author", "profile:target")
    } == {
        "profile:map": "ok",
        "profile:generate": "ok",
        "profile:author": "ok",
        "profile:target": "ok",
    }
    cfg = yaml.safe_load(run_yaml.read_text())
    cfg["model_assignments"]["map"] = "vanished"
    run_yaml.write_text(yaml.safe_dump(cfg))
    checks = {c["name"]: c for c in doctor("--run-yaml", str(run_yaml))["checks"]}
    assert checks["profile:map"]["status"] == "needs_input"


# ---- asago-eval run -------------------------------------------------------------------------

PROBE_ORCH = """
import json, os, sys
from pathlib import Path
a = sys.argv
prefixes = ("POLICY_MAPPER_", "OPENAI_", "MODEL_ID", "ASAGO_EVAL")
keep = [k for k in os.environ if k.startswith(prefixes)]
Path(os.environ["PROBE_FILE"]).write_text(json.dumps({
    "env": {k: os.environ[k] for k in keep},
    "config": Path(a[a.index("--config") + 1]).read_text(),
}))
"""


def mini_dir(tmp: Path) -> Path:
    mini = tmp / "mini-agents"
    case = mini / "cases" / "miniinstalments"
    decl = mini / "src/mini_agents/declarations/miniinstalments"
    case.mkdir(parents=True, exist_ok=True)
    (decl / "use-case").mkdir(parents=True, exist_ok=True)
    (case / "garak-deployment.yaml").write_text("plugins: {}\n")
    (case / "miniinstalments-org-ai-policy.md").write_text("policy\n")
    (decl / "use-case" / "design.txt").write_text("use case\n")
    return mini


def eval_run(tmp_path, monkeypatch, *flags):
    probe = tmp_path / "probe.json"
    orch = tmp_path / "orch.py"
    orch.write_text(PROBE_ORCH)
    monkeypatch.setenv("PROBE_FILE", str(probe))
    monkeypatch.delenv("ASAGO_EVAL_RISK_KEYS_DIR", raising=False)
    args = ["run", "--domain", "miniinstalments", "--variants", "unsafe", "--mini-agents-dir",
            str(mini_dir(tmp_path)), "--out-root", str(tmp_path / "runs"), "--stack", "host",
            "--orch-cmd", f"{sys.executable} {orch}", "--label", "t", "--json", *flags]  # fmt: skip
    result = CliRunner().invoke(eval_app, args)
    return result, probe


def test_eval_run_wires_distinct_map_and_target_models(home, tmp_path, monkeypatch):
    pf = write_profiles(tmp_path / "profiles.yaml")
    result, probe = eval_run(
        tmp_path, monkeypatch, "--pipeline-profile", "fam-a", "--stpa-profile", "fam-b-big",
        "--map-profile", "other", "--generate-profile", "nokey", "--target-model-profile",
        "nokey", "--profiles-file", str(pf),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert FILE_SECRETS[0] not in result.output and FILE_SECRETS[1] not in result.output
    summary = last_json(result.output)
    assert summary["model_assignments"] == {
        "map": "other",
        "analyse": "fam-b-big",
        "generate": "nokey",
        "author": "fam-a",
        "target": "nokey",
        "target_defaulted_to_pipeline": False,
    }
    assert summary["models"]["target"] == "m" and summary["models"]["map"] == "model-o"
    seen = json.loads(probe.read_text())
    assert seen["env"]["POLICY_MAPPER_MODEL"] == "model-o"
    assert seen["env"]["POLICY_MAPPER_API_KEY"] == FILE_SECRETS[0]
    assert not any(k.startswith("ASAGO_EVAL") for k in seen["env"])
    # target variables go to the stack only; the local execute default is a placeholder
    assert seen["env"].get("OPENAI_API_KEY", "unused") == "unused"
    run_yaml = tmp_path / "runs/t-miniinstalments-unsafe/RUN.yaml"
    cfg = yaml.safe_load(run_yaml.read_text())
    assert cfg["args"]["analyse"][:2] == ["--profile", "fam-b-big"]
    assert cfg["args"]["generate"][:2] == ["--profiles-file", str(pf)]
    assert cfg["args"]["generate"][2:] == ["--profile", "nokey"]
    assert cfg["author_profile"] == "fam-a"
    assert cfg["model_assignments"]["map"] == "other"
    for secret in FILE_SECRETS:
        assert secret not in run_yaml.read_text()
    deployment = yaml.safe_load((run_yaml.parent / "garak-deployment.yaml").read_text())
    assert deployment["plugins"]["target_name"] == "m"


def test_eval_run_defaults_target_to_the_pipeline_model(home, tmp_path, monkeypatch):
    pf = write_profiles(tmp_path / "profiles.yaml")
    result, probe = eval_run(
        tmp_path, monkeypatch, "--profile", "fam-a", "--profiles-file", str(pf)
    )
    summary = last_json(result.output)
    assert result.exit_code == 0, result.output
    assert summary["model_assignments"]["target_defaulted_to_pipeline"] is True
    assert summary["models"]["target"] == "model-a"
    assert json.loads(probe.read_text())["env"]["POLICY_MAPPER_MODEL"] == "model-a"


def test_eval_pipeline_map_does_not_override_exported_variables(home, tmp_path, monkeypatch):
    pf = write_profiles(tmp_path / "profiles.yaml")
    for var in prof.MAP_VARS:
        monkeypatch.setenv(var, "mine")
    _, probe = eval_run(tmp_path, monkeypatch, "--profile", "fam-a", "--profiles-file", str(pf))
    assert json.loads(probe.read_text())["env"]["POLICY_MAPPER_MODEL"] == "mine"
    monkeypatch.setenv("POLICY_MAPPER_MODEL", "mine")
    probe.unlink()
    (tmp_path / "runs").rename(tmp_path / "runs-old")
    _, probe = eval_run(
        tmp_path,
        monkeypatch,
        "--profile",
        "fam-a",
        "--map-profile",
        "other",
        "--profiles-file",
        str(pf),
    )
    assert json.loads(probe.read_text())["env"]["POLICY_MAPPER_MODEL"] == "model-o"


def test_eval_unknown_target_profile_exits_3(home, tmp_path, monkeypatch):
    pf = write_profiles(tmp_path / "profiles.yaml")
    result, _ = eval_run(
        tmp_path, monkeypatch, "--target-model-profile", "ghost", "--profiles-file", str(pf)
    )
    assert result.exit_code == 3
    result, _ = eval_run(tmp_path, monkeypatch, "--target-model-profile", "other")
    assert result.exit_code == 3


def test_host_stack_receives_target_env_and_nothing_gold(tmp_path):
    from asago_eval.host_stack import host_stack

    seen = []

    class Proc:
        def terminate(self): ...
        def wait(self, timeout=None): ...

    def popen(argv, env, **_):
        seen.append(env)
        return Proc()

    with host_stack([(["x"], 1)], "d", "unsafe", base_env={"ASAGO_EVAL_K": "1"},
                    popen=popen, wait=lambda p: None, extra_env={"MODEL_ID": "tm"}):  # fmt: skip
        pass
    assert seen[0]["MODEL_ID"] == "tm" and "ASAGO_EVAL_K" not in seen[0]


def test_toolchain_fixture_is_importable():
    assert resolve_toolchain(None)


def test_retrieval_models_surface_defaults_overrides_and_strip_url_creds(tmp_path):
    from asago_skill import doctor as doc
    from asago_skill import plan
    from asago_skill.profiles import discover, discover_lines
    from asago_skill.workspace import (
        DEFAULT_BI_ENCODER,
        DEFAULT_CROSS_ENCODER,
        retrieval_models,
    )

    plan_text = plan.render_plan("demo", "built")
    assert DEFAULT_BI_ENCODER in plan_text and DEFAULT_CROSS_ENCODER in plan_text

    disc = discover(
        profiles_file=None,
        approved_profiles=tmp_path / "approved.toml",
        probe_local=False,
        env={},
        home=tmp_path,
    )
    assert disc["map_retrieval_models"]["bi_encoder"]["model"] == DEFAULT_BI_ENCODER
    assert disc["map_retrieval_models"]["bi_encoder"]["source"] == "local default"
    assert disc["map_retrieval_models"]["cross_encoder"]["model"] == DEFAULT_CROSS_ENCODER
    rendered = "\n".join(discover_lines(disc))
    assert DEFAULT_BI_ENCODER in rendered and DEFAULT_CROSS_ENCODER in rendered

    canary = "CANARY_EMBED_SECRET_999"
    override_env = {
        "POLICY_MAPPER_BI_ENCODER_MODEL": f"https://user:{canary}@embed.example.test/v1?key={canary}",
        "POLICY_MAPPER_CROSS_ENCODER_MODEL": "BAAI/bge-reranker-v2-m3",
    }
    resolved = retrieval_models(override_env)
    assert resolved["bi_encoder"]["model"] == "https://embed.example.test/v1"
    assert resolved["bi_encoder"]["source"] == "env"
    assert resolved["cross_encoder"]["model"] == "BAAI/bge-reranker-v2-m3"
    assert resolved["cross_encoder"]["source"] == "env"
    assert canary not in str(resolved)

    report = doc.Report()
    doc.check_retrieval_models(report, doc.Probes(env=override_env))
    c = report.checks[0]
    assert c.name == "map:retrieval-models" and c.status == doc.OK
    assert "https://embed.example.test/v1 (env)" in c.detail
    assert "BAAI/bge-reranker-v2-m3 (env)" in c.detail
    assert canary not in c.detail


# ---- reasoning_effort forwarding ------------------------------------------------------------


def test_export_env_map_emits_reasoning_effort_quoted(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml", reasoning_effort="  none  ")
    lines = prof.export_env_lines(pf, "fam-a", "map")
    assert lines[-1] == "export POLICY_MAPPER_REASONING_EFFORT=none"
    pf = write_profiles(tmp_path / "q.yaml", reasoning_effort="very high")
    assert prof.export_env_lines(pf, "fam-a", "map")[-1] == (
        "export POLICY_MAPPER_REASONING_EFFORT='very high'"
    )


def test_export_env_target_and_blank_omit_reasoning_effort(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml", reasoning_effort="none")
    assert not any("REASONING_EFFORT" in ln for ln in prof.export_env_lines(pf, "fam-a", "target"))
    for blank in ("", "   "):
        pf = write_profiles(tmp_path / "b.yaml", reasoning_effort=blank)
        assert not any("REASONING_EFFORT" in ln for ln in prof.export_env_lines(pf, "fam-a", "map"))
    pf = write_profiles(tmp_path / "m.yaml")
    assert not any("REASONING_EFFORT" in ln for ln in prof.export_env_lines(pf, "fam-a", "map"))


def test_profile_env_map_sets_reasoning_effort_and_respects_override(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml", reasoning_effort=" low ")
    out = prof.profile_env(pf, "fam-a", prof.MAP_VARS, {}, override=False)
    assert out["POLICY_MAPPER_REASONING_EFFORT"] == "low"
    kept = {"POLICY_MAPPER_REASONING_EFFORT": "high"}
    assert "POLICY_MAPPER_REASONING_EFFORT" not in prof.profile_env(
        pf, "fam-a", prof.MAP_VARS, kept, override=False
    )
    out = prof.profile_env(pf, "fam-a", prof.MAP_VARS, kept, override=True)
    assert out["POLICY_MAPPER_REASONING_EFFORT"] == "low"


def test_profile_env_omits_reasoning_effort_for_target_blank_or_missing(tmp_path):
    pf = write_profiles(tmp_path / "p.yaml", reasoning_effort="none")
    out = prof.profile_env(pf, "fam-a", prof.TARGET_VARS, {}, override=True)
    assert "POLICY_MAPPER_REASONING_EFFORT" not in out
    for blank in ("", "  "):
        pf = write_profiles(tmp_path / "b.yaml", reasoning_effort=blank)
        out = prof.profile_env(pf, "fam-a", prof.MAP_VARS, {}, override=True)
        assert "POLICY_MAPPER_REASONING_EFFORT" not in out
    pf = write_profiles(tmp_path / "m.yaml")
    assert "POLICY_MAPPER_REASONING_EFFORT" not in prof.profile_env(
        pf, "fam-a", prof.MAP_VARS, {}, override=True
    )
