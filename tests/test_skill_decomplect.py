"""The shared MCP helper, the one deployment parser and the shared run assembly."""

import ast
import json
import os
import sys
from pathlib import Path

import pytest
import yaml
from asago_orch.stages import load_config

from asago_skill import _mcp_http, bridge
from asago_skill import doctor as doc
from asago_skill import init as init_mod
from asago_skill.workspace import (
    DeploymentInfo,
    ModelArgs,
    parse_deployment,
    resolve_toolchain,
)

WORKSPACE = Path(os.environ.get("ASAGO_TEST_WORKSPACE", Path(__file__).resolve().parents[2]))
needs_cases = pytest.mark.skipif(
    not (WORKSPACE / "mini-agents" / "cases").is_dir(), reason="no mini-agents checkout"
)


@pytest.mark.parametrize("module", [_mcp_http, bridge])
def test_bridge_and_mcp_helper_import_only_the_standard_library(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            roots.add((node.module or "").split(".")[0])
    assert roots <= set(sys.stdlib_module_names) | {"__future__"}


def test_json_or_sse_reads_json_and_sse_bodies():
    assert _mcp_http.json_or_sse('{"result": {}}') == {"result": {}}
    sse = 'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {"a": 1}}\n\n'
    assert _mcp_http.json_or_sse(sse)["result"] == {"a": 1}
    assert _mcp_http.json_or_sse("") is None
    assert _mcp_http.json_or_sse("not json") is None
    assert _mcp_http.json_or_sse("[1, 2]") is None


def test_json_or_sse_prefers_the_response_over_a_notification():
    sse = (
        'data: {"jsonrpc": "2.0", "method": "notifications/message"}\n\n'
        'data: {"jsonrpc": "2.0", "id": 2, "result": {"ok": true}}\n\n'
    )
    assert _mcp_http.json_or_sse(sse)["result"] == {"ok": True}
    only = 'data: {"jsonrpc": "2.0", "method": "notifications/message"}\n'
    assert _mcp_http.json_or_sse(only)["method"] == "notifications/message"


def test_initialize_payload_names_the_client_and_the_protocol():
    payload = _mcp_http.initialize_payload("me", "9")
    assert payload["method"] == "initialize" and payload["id"] == 1
    assert payload["params"]["protocolVersion"] == _mcp_http.MCP_PROTOCOL_VERSION
    assert payload["params"]["clientInfo"] == {"name": "me", "version": "9"}
    assert _mcp_http.initialize_payload("me")["params"]["clientInfo"]["version"] == "0"
    assert json.loads(doc.MCP_INITIALIZE)["params"]["clientInfo"]["name"] == "asago-doctor"


DEPLOYMENT = {
    "plugins": {
        "target_name": "model-x",
        "generators": {"openai": {"OpenAIResponsesGenerator": {"uri": "http://127.0.0.1:9421/v1"}}},
        "injectors": {
            "mimcp": {
                "MiMCPInjector": {
                    "host": "http://127.0.0.1:8001",
                    "advertised_base": "http://mimcp:8001",
                    "surfaces": {"s": {"upstream": "http://target:9401/mcp"}},
                }
            }
        },
    },
    "run": {"generations": 4},
}


def test_parse_deployment_reads_ports_name_and_generations():
    info = parse_deployment(DEPLOYMENT)
    assert info == DeploymentInfo(9421, 8001, None, "model-x", 4)
    assert info.ports() == {"gateway": 9421, "mimcp": 8001}


def test_parse_deployment_tries_host_then_advertised_base_then_uri():
    def mimcp(**cfg):
        injectors = {"m": {"MiMCPInjector": cfg}}
        return parse_deployment({"plugins": {"injectors": injectors}}).mimcp_port

    assert mimcp(advertised_base="http://localhost:8005") == 8005
    assert mimcp(uri="http://[::1]:8006") == 8006
    assert mimcp(host="http://127.0.0.1:8007", advertised_base="http://127.0.0.1:8008") == 8007
    assert mimcp(host="http://10.0.0.5:8009") is None


@pytest.mark.parametrize("value", [None, [], "x", {"plugins": []}, {"plugins": {"run": 1}}])
def test_parse_deployment_of_nonsense_names_nothing(value):
    assert parse_deployment(value) == DeploymentInfo()


def test_parse_deployment_ignores_a_boolean_generation_count():
    assert parse_deployment({"plugins": {}, "run": {"generations": True}}).generations is None


def test_run_yaml_settings_reads_each_deployment_once(tmp_path, monkeypatch):
    (tmp_path / "gd.yaml").write_text(yaml.safe_dump(DEPLOYMENT), encoding="utf-8")
    run_yaml = tmp_path / "RUN.yaml"
    run_yaml.write_text(yaml.safe_dump({"garak": {"deployment": "gd.yaml"}}), encoding="utf-8")
    reads = []
    real = doc.load_deployment
    monkeypatch.setattr(doc, "load_deployment", lambda p: reads.append(p) or real(p))
    settings = doc.run_yaml_settings(run_yaml)
    assert len(reads) == 1
    assert settings["ports"] == {"gateway": 9421, "mimcp": 8001}
    assert settings["mimcp_port"] == 8001


def test_run_yaml_settings_without_a_deployment_names_no_ports(tmp_path):
    run_yaml = tmp_path / "RUN.yaml"
    run_yaml.write_text("{}\n", encoding="utf-8")
    settings = doc.run_yaml_settings(run_yaml)
    assert settings["ports"] == {} and settings["mimcp_port"] is None


@needs_cases
@pytest.mark.parametrize("stack", ["compose", "host"])
def test_init_demo_writes_target_model_and_generations(tmp_path, stack):
    result = init_mod.init_demo(
        toolchain=resolve_toolchain(None),
        domain="miniinstalments",
        stack=stack,
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
        generations=5,
        model_id="real-model",
        model=ModelArgs(author_profile="author"),
    )
    cfg = yaml.safe_load(result.run_yaml.read_text(encoding="utf-8"))
    assert cfg["target_model"] == "real-model"
    assert cfg["generations"] == 5
    assert load_config(result.run_yaml)["generations"] == 5


@needs_cases
def test_init_demo_without_a_model_id_keeps_the_placeholder_out_of_run_yaml(tmp_path):
    result = init_mod.init_demo(
        toolchain=resolve_toolchain(None),
        domain="miniinstalments",
        workspace=WORKSPACE,
        out_dir=tmp_path / "run",
    )
    cfg = yaml.safe_load(result.run_yaml.read_text(encoding="utf-8"))
    assert "target_model" not in cfg
    assert cfg["generations"] == 2
