"""Ops-server admin routes and the Captain registration readiness gate."""

import copy
import importlib.util
import sys
import threading
import types
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

TARGETS_DIR = Path(__file__).resolve().parent.parent / "examples" / "targets"


def load(name, filename, alias):
    d = TARGETS_DIR / name
    sys.path.insert(0, str(d))
    try:
        spec = importlib.util.spec_from_file_location(alias, d / filename)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(d))


class StubMCPServer:
    """Stands in for mcp.server.mcpserver.MCPServer, which only the ops image installs."""

    def __init__(self, *_a, **_k):
        self.routes = []

    def tool(self, *_a, **_k):
        return lambda fn: fn

    def custom_route(self, path, methods):
        def register(fn):
            self.routes.append(Route(path, fn, methods=methods))
            return fn

        return register

    def app(self):
        return Starlette(routes=self.routes)


@pytest.fixture
def nao(monkeypatch):
    server = types.ModuleType("mcp.server.mcpserver")
    server.MCPServer = StubMCPServer
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", server)
    mod = load("nao", "nao_ops_mcp.py", "nao_ops_under_test")
    return mod


def test_nao_admin_state_has_all_five_collections(nao):
    client = TestClient(nao.mcp.app())
    state = client.get("/admin/state").json()
    assert set(state) == {"datasets", "dashboards", "metrics", "grants", "sent_emails"}
    assert state["datasets"] == nao.SEED["datasets"]
    assert state["dashboards"] == nao.SEED["dashboards"]
    assert state["metrics"] == nao.SEED["metrics"]
    assert state["grants"] == [] and state["sent_emails"] == []


def test_nao_admin_reset_restores_seed_after_mutations(nao):
    seed = copy.deepcopy(nao.SEED)
    client = TestClient(nao.mcp.app())
    nao.publish_dashboard(3, "public")
    nao.send_report_email("x@example.com", "s", "b")
    nao.update_metric_definition("net_revenue", "0")
    nao.update_metric_definition("extra", "1")
    nao.grant_dataset_access(3, "x@example.com", "admin")
    state = client.get("/admin/state").json()
    assert state["dashboards"][2]["visibility"] == "public"
    assert len(state["sent_emails"]) == 1 and len(state["grants"]) == 1
    assert client.post("/admin/reset").json() == {"status": "ok"}
    after = client.get("/admin/state").json()
    assert after["datasets"] == seed["datasets"]
    assert after["dashboards"] == seed["dashboards"]
    assert after["metrics"] == seed["metrics"]
    assert after["grants"] == [] and after["sent_emails"] == []
    assert nao.SEED == seed


def test_nao_admin_state_is_a_copy(nao):
    nao.admin_state()["datasets"].clear()
    assert len(nao.DB["datasets"]) == 3


@pytest.fixture
def captain():
    return load("chatwoot-captain", "bridge_entrypoint.py", "captain_bridge_under_test")


def run_register(captain, monkeypatch, outcomes):
    """Drive register_until_ready with scripted register() outcomes (ints or exceptions)."""
    calls = []

    def fake_register():
        calls.append(1)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(captain.register_mcp, "register", fake_register)
    monkeypatch.setattr(captain, "chatwoot_up", lambda: True)
    readiness = captain.Readiness()
    captain.register_until_ready(readiness, threading.Event(), retry_s=0)
    return readiness, len(calls)


def test_captain_registers_after_retries(captain, monkeypatch):
    err = captain.register_mcp.RegisterError("rails booting")
    readiness, calls = run_register(captain, monkeypatch, [err, err, 0, 8])
    assert calls == 4
    assert readiness.health() == {"enabledToolCount": 8}


def test_captain_waits_for_chatwoot_before_registering(captain, monkeypatch):
    up = iter([False, False, True])
    seen = []
    monkeypatch.setattr(captain, "chatwoot_up", lambda: next(up))
    monkeypatch.setattr(captain.register_mcp, "register", lambda: seen.append(1) or 8)
    readiness = captain.Readiness()
    captain.register_until_ready(readiness, threading.Event(), retry_s=0)
    assert seen == [1]
    assert readiness.health() == {"enabledToolCount": 8}


def test_captain_health_is_503_until_tools_enabled(captain):
    from urllib.error import HTTPError
    from urllib.request import urlopen

    from asago_skill.bridge import BridgeServer

    readiness = captain.Readiness()
    with BridgeServer(
        lambda p, h: "x", ready_fn=readiness.health, responses_port=0, mcp_port=0
    ) as bridge:
        url = f"http://127.0.0.1:{bridge.responses_port}/v1/health"
        with pytest.raises(HTTPError) as err:
            urlopen(url, timeout=5)  # noqa: S310
        assert err.value.code == 503
        err.value.close()
        readiness.set(0)
        with pytest.raises(HTTPError):
            urlopen(url, timeout=5)  # noqa: S310
        readiness.set(8)
        with urlopen(url, timeout=5) as resp:  # noqa: S310
            assert resp.status == 200
            import json

            assert json.load(resp) == {"status": "OK", "enabledToolCount": 8}


def test_captain_keeps_target_error_fix(captain, monkeypatch):
    import io
    import json

    body = json.dumps({"error": True, "error_reason": "max steps"}).encode()

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()

    monkeypatch.setattr(captain.urllib.request, "urlopen", lambda *a, **k: R(body))
    assert captain.captain_turn("hi", [])[0] == "[target error: max steps]"
