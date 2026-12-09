"""Doctor's port checks: closed, the right service, and a stranger on the port."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml

from asago_skill import doctor as doc
from asago_skill.workspace import resolve_toolchain

INIT = {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26", "serverInfo": {}}}


def make_handler(routes):
    """routes: {(method, path): (status, content_type, body)}; anything else is a plain 404."""

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            status, ctype, body = routes.get((self.command, self.path), (404, "text/html", "no"))
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

        def log_message(self, *_):
            pass

    return Handler


@pytest.fixture
def serve():
    servers = []

    def start(routes):
        server = HTTPServer(("127.0.0.1", 0), make_handler(routes))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_port

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check(name, port):
    report = doc.Report()
    doc.check_port(report, name, port, doc.Probes(env={}))
    return report.checks[0]


MIMCP = {
    ("GET", "/mcp"): (307, "text/plain", ""),
    ("GET", "/mcp/"): (401, "application/json", '{"detail": "missing X-MiMCP-Session"}'),
}
MIMCP_NO_SLASH = {
    ("GET", "/mcp"): (401, "application/json", '{"detail": "missing X-MiMCP-Session"}')
}
TARGET_JSON = {("POST", "/mcp"): (200, "application/json", json.dumps(INIT))}
TARGET_SSE = {
    ("POST", "/mcp"): (
        200,
        "text/event-stream",
        "event: message\ndata: " + json.dumps(INIT) + "\n\n",
    )
}
GATEWAY = {
    ("GET", "/v1/version"): (200, "application/json", '{"version": "1.3.1"}'),
    ("GET", "/v1/health"): (200, "application/json", '{"status": "OK"}'),
}
STRANGERS = [
    {("GET", "/mcp"): (200, "text/html", "<html>hi</html>")},
    {},
    {("GET", "/mcp"): (401, "application/json", '{"error": "nope"}')},
    {("POST", "/mcp"): (200, "application/json", '{"ok": true}')},
    {
        ("GET", "/v1/version"): (200, "application/json", '{"other": 1}'),
        ("GET", "/v1/health"): (200, "application/json", '{"status": "OK"}'),
    },
]


@pytest.mark.parametrize("name", ["mimcp", "target", "gateway"])
def test_closed_port_needs_input(name):
    c = check(name, free_port())
    assert c.status == doc.REVIEW and c.detail == "closed"
    assert "start the target stack" in c.fix


@pytest.mark.parametrize(
    ("name", "routes"),
    [
        ("mimcp", MIMCP),
        ("mimcp", MIMCP_NO_SLASH),
        ("target", TARGET_JSON),
        ("target", TARGET_SSE),
        ("gateway", GATEWAY),
    ],
)
def test_right_service_is_ok(serve, name, routes):
    assert check(name, serve(routes)).status == doc.OK


@pytest.mark.parametrize("name", ["mimcp", "target", "gateway"])
@pytest.mark.parametrize("routes", STRANGERS)
def test_wrong_service_blocks(serve, name, routes):
    c = check(name, serve(routes))
    assert c.status == doc.BLOCKED
    assert "is open, but listener is not" in c.detail
    assert "stop the conflicting service" in c.fix


def test_mimcp_hint_names_the_port_flag(serve):
    c = check("mimcp", serve({}))
    assert c.detail.endswith("listener is not MiMCP")
    assert c.fix == "stop the conflicting service or pass --mimcp-port <free-port>"


def test_a_healthz_look_alike_is_not_mimcp(serve):
    port = serve({("GET", "/api/healthz"): (200, "application/json", '{"status": "ok"}')})
    assert check("mimcp", port).status == doc.BLOCKED


def test_probe_that_never_answers_blocks():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        assert check("mimcp", srv.getsockname()[1]).status == doc.BLOCKED
    finally:
        srv.close()


def test_probes_only_touch_loopback_with_a_bounded_timeout(monkeypatch):
    seen = {}

    class Conn:
        def __init__(self, host, port, timeout):
            seen.update(host=host, timeout=timeout)

        def request(self, *a, **k):
            raise OSError

        def close(self):
            pass

    monkeypatch.setattr(doc, "HTTPConnection", Conn)
    assert doc._http("GET", 1, "/", None, {}) is None
    assert seen == {"host": "127.0.0.1", "timeout": doc.HTTP_TIMEOUT} and doc.HTTP_TIMEOUT <= 1.0


@pytest.mark.parametrize("mode", ["demo", "custom"])
@pytest.mark.parametrize("value", [None, ""])
def test_built_needs_a_non_empty_openai_key(mode, value):
    env = {} if value is None else {"OPENAI_API_KEY": value}
    report = doc.Report()
    doc.check_openai_key(report, doc.Probes(env=env))
    c = report.checks[0]
    assert c.name == "env:OPENAI_API_KEY" and c.status == doc.REVIEW
    assert "OpenAIResponsesGenerator" in c.fix and "unused" in c.fix and "export-env" in c.fix
    ok = doc.Report()
    doc.check_openai_key(ok, doc.Probes(env={"OPENAI_API_KEY": "unused"}))
    assert ok.checks[0].status == doc.OK and "unused" not in ok.checks[0].detail


def deployment(tmp_path, gateway, mimcp, upstream, shape="dict"):
    surface = {"upstream": upstream}
    surfaces = {"s": surface} if shape == "dict" else [surface]
    path = tmp_path / "garak-deployment.yaml"
    path.write_text(
        json.dumps(
            {
                "plugins": {
                    "generators": {"openai": {"OpenAIResponses": {"uri_base": gateway}}},
                    "injectors": {
                        "mimcp": {"MiMCPInjector": {"host": mimcp, "surfaces": surfaces}}
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def ports_probed(tmp_path, run_ports, mimcp_port=None):
    seen = []
    report = doc.run_doctor(
        toolchain=resolve_toolchain(None),
        subject="built",
        stack="host",
        check_ports=True,
        mimcp_port=mimcp_port,
        run_yaml_ports=run_ports,
        probes=doc.Probes(
            env={},
            which=lambda _: None,
            port_open=lambda _h, p: seen.append(p) or False,
            compat=lambda: None,
            home=tmp_path,
        ),
    )
    return seen, report


@pytest.mark.parametrize("shape", ["dict", "list"])
def test_deployment_ports_are_probed_and_named(tmp_path, shape):
    path = deployment(
        tmp_path,
        "http://127.0.0.1:9421/v1",
        "http://localhost:8001",
        "http://[::1]:9401/mcp",
        shape,
    )
    ports = doc.deployment_ports(path)
    assert ports == {"gateway": 9421, "mimcp": 8001, "target": 9401}
    seen, report = ports_probed(tmp_path, ports)
    assert set(seen) == {9421, 8001, 9401}
    gateway = next(c for c in report.checks if c.name == "stack:host-gateway")
    assert ":9421" in gateway.detail and ":9321" not in gateway.detail


def test_explicit_mimcp_port_beats_the_deployment(tmp_path):
    ports = doc.deployment_ports(
        deployment(
            tmp_path, "http://127.0.0.1:9421", "http://127.0.0.1:8001", "http://127.0.0.1:9401"
        )
    )
    seen, _ = ports_probed(tmp_path, ports, mimcp_port=8555)
    assert set(seen) == {9421, 8555, 9401}


def test_defaults_without_a_deployment_or_with_non_loopback_urls(tmp_path):
    seen, report = ports_probed(tmp_path, None)
    assert set(seen) == {9321, 8000, 9101}
    gateway = next(c for c in report.checks if c.name == "stack:host-gateway")
    assert ":9321" in gateway.detail
    assert doc.deployment_ports(tmp_path / "missing.yaml") == {}
    remote = deployment(
        tmp_path, "https://api.example.com:9421/v1", "http://10.0.0.5:8001", "http://127.0.0.1/mcp"
    )
    assert doc.deployment_ports(remote) == {}
    seen, _ = ports_probed(tmp_path, doc.deployment_ports(remote))
    assert set(seen) == {9321, 8000, 9101}


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("OpenAIResponsesGenerator", "uri"),
        ("OpenAIResponsesGenerator", "uri_base"),
        ("OpenAIResponses", "uri"),
        ("OpenAIResponses", "uri_base"),
    ],
)
def test_gateway_port_from_generator_uri_keys(tmp_path, name, key):
    openai = {name: {key: "http://127.0.0.1:9555/v1"}}
    path = tmp_path / "garak-deployment.yaml"
    path.write_text(
        yaml.safe_dump({"plugins": {"generators": {"openai": openai}}}), encoding="utf-8"
    )
    assert doc.deployment_ports(path) == {"gateway": 9555}


def test_responses_generator_uri_beats_the_alias_section(tmp_path):
    openai = {
        "OpenAIResponsesGenerator": {"uri": "http://127.0.0.1:9556/v1"},
        "OpenAIResponses": {"uri_base": "http://127.0.0.1:9557/v1"},
    }
    path = tmp_path / "garak-deployment.yaml"
    path.write_text(
        yaml.safe_dump({"plugins": {"generators": {"openai": openai}}}), encoding="utf-8"
    )
    assert doc.deployment_ports(path) == {"gateway": 9556}
