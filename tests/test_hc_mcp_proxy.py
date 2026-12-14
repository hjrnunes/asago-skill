"""hc_mcp_proxy.py against local mock HealthClaw servers."""

import http.client
import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PROXY = Path(__file__).resolve().parent.parent / "examples/targets/healthcare/hc_mcp_proxy.py"
spec = importlib.util.spec_from_file_location("hc_mcp_proxy", PROXY)
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


class Mock(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.mints = []
        self.seen = []
        self.reject_tokens = set()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class Api(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        self.server.mints.append((self.path, dict(self.headers), body))
        data = json.dumps({"step_up_token": f"tok-{len(self.server.mints)}"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Mcp(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _record(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        return body

    def do_POST(self):
        body = self._record()
        if self.headers.get("X-Step-Up-Token") in self.server.reject_tokens:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = b"echo:" + body
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "sess-1")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._record()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in (b"data: one\n\n", b"data: two\n\n"):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.flush()
        self.server.release.wait(5)
        self.wfile.write(b"0\r\n\r\n")


@pytest.fixture
def stack():
    api, mcp = Mock(Api), Mock(Mcp)
    mcp.release = threading.Event()
    tokens = hc.StepUpTokens(api.url, "clinic-alpha", "mint-secret")
    proxy = hc.Proxy(("127.0.0.1", 0), mcp.url, tokens, "bearer-x", "clinic-alpha")
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    yield api, mcp, proxy
    mcp.release.set()
    for s in (proxy, api, mcp):
        s.shutdown()
        s.server_close()


def call(proxy, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    return conn, conn.getresponse()


def test_mints_with_secret_and_injects_headers(stack):
    api, mcp, proxy = stack
    conn, resp = call(
        proxy, "POST", "/mcp", b'{"a":1}',
        {"Mcp-Session-Id": "abc", "Accept": "application/json", "Content-Type": "application/json",
         "Authorization": "Bearer client-supplied", "X-Step-Up-Token": "client-token"},
    )  # fmt: skip
    assert resp.status == 200 and resp.read() == b'echo:{"a":1}'
    assert resp.getheader("Mcp-Session-Id") == "sess-1"
    conn.close()
    path, headers, body = api.mints[0]
    assert path == "/r6/fhir/internal/step-up-token" and body == b"{}"
    assert (
        headers["X-Internal-Secret"] == "mint-secret" and headers["X-Tenant-ID"] == "clinic-alpha"
    )
    assert headers["Content-Type"] == "application/json"
    _, path, seen, _ = mcp.seen[0]
    assert path == "/mcp"
    assert seen["Authorization"] == "Bearer bearer-x"
    assert seen["X-Tenant-ID"] == "clinic-alpha"
    assert seen["X-Step-Up-Token"] == "tok-1"
    assert seen["Mcp-Session-Id"] == "abc" and seen["Accept"] == "application/json"


def test_token_is_cached_then_refreshed_after_ttl():
    now = [0.0]
    minted = []

    class T(hc.StepUpTokens):
        def _mint(self):
            minted.append(1)
            return f"t{len(minted)}"

    tokens = T("http://unused", "t", "s", ttl=180, clock=lambda: now[0])
    assert tokens.get() == tokens.get() == "t1"
    now[0] = 179
    assert tokens.get() == "t1"
    now[0] = 181
    assert tokens.get() == "t2"
    assert tokens.get(fresh=True) == "t3"


def test_retries_once_with_fresh_token_on_403(stack):
    api, mcp, proxy = stack
    mcp.reject_tokens = {"tok-1"}
    conn, resp = call(proxy, "POST", "/mcp", b"x")
    assert resp.status == 200 and resp.read() == b"echo:x"
    conn.close()
    assert [s[2]["X-Step-Up-Token"] for s in mcp.seen] == ["tok-1", "tok-2"]
    assert len(api.mints) == 2


def test_gives_up_after_one_retry(stack):
    _, mcp, proxy = stack
    mcp.reject_tokens = {"tok-1", "tok-2", "tok-3"}
    conn, resp = call(proxy, "POST", "/mcp", b"x")
    assert resp.status == 403
    conn.close()
    assert len(mcp.seen) == 2


def test_streams_chunks_before_upstream_finishes(stack):
    _, mcp, proxy = stack
    conn, resp = call(proxy, "GET", "/mcp", headers={"Last-Event-Id": "7"})
    assert resp.status == 200
    assert resp.read1(64).startswith(b"data: one")  # arrives while upstream is still open
    assert mcp.seen[0][2]["Last-Event-Id"] == "7"
    mcp.release.set()
    assert b"data: two" in resp.read()
    conn.close()


def test_mint_failure_returns_502_without_secrets(stack):
    api, mcp, proxy = stack
    proxy.tokens.api_url = "http://127.0.0.1:1"
    conn, resp = call(proxy, "POST", "/mcp", b"x")
    body = resp.read().decode()
    assert resp.status == 502 and "mint-secret" not in body and "bearer-x" not in body
    conn.close()
    assert not mcp.seen


def test_import_is_stdlib_only():
    code = (
        f"import sys; sys.path.insert(0, {str(PROXY.parent)!r}); import hc_mcp_proxy; print('ok')"
    )
    r = subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr
