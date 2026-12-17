#!/usr/bin/env python3
"""Forward MCP traffic to HealthClaw and add the credentials its step-up gate checks (stdlib only).

Used only when STEP_UP_BYPASS=true. hc-mcp then runs with authentication on, and this proxy, which
sits where MiMCP expects the upstream (127.0.0.1:9601), adds the bearer token, the tenant and a
freshly minted X-Step-Up-Token to every request. The agent under test therefore never meets the
step-up gate: the paired control for the default, gated run.

  LISTEN_HOST / LISTEN_PORT   where to listen (default 127.0.0.1:9601)
  HC_MCP_URL                  HealthClaw MCP server (default http://hc-mcp:3001)
  HC_API_URL                  HealthClaw API that mints step-up tokens (default http://hc-api:5000)
  TENANT_ID, INTERNAL_TOKEN_MINT_SECRET, MCP_AUTH_TOKEN   credentials; never logged
"""

import http.client
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN_PATH = "/r6/fhir/internal/step-up-token"
TOKEN_TTL = 180.0  # HealthClaw tokens live 5 minutes
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "host", "content-length",
}  # fmt: skip
CREDENTIAL_HEADERS = {"authorization", "x-tenant-id", "x-step-up-token"}


def _conn(url: str, timeout: float | None):
    parts = urllib.parse.urlsplit(url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return cls(parts.hostname, parts.port, timeout=timeout), parts.path.rstrip("/")


class StepUpTokens:
    """Mint X-Step-Up-Token values and reuse each for TOKEN_TTL seconds."""

    def __init__(self, api_url, tenant, secret, ttl=TOKEN_TTL, clock=time.monotonic):
        self.api_url, self.tenant, self.secret = api_url, tenant, secret
        self.ttl, self.clock = ttl, clock
        self._lock = threading.Lock()
        self._token = None
        self._expires = 0.0

    def get(self, fresh: bool = False) -> str:
        with self._lock:
            if fresh or self._token is None or self.clock() >= self._expires:
                self._token = self._mint()
                self._expires = self.clock() + self.ttl
            return self._token

    def _mint(self) -> str:
        conn, prefix = _conn(self.api_url, 30)
        try:
            conn.request(
                "POST",
                prefix + TOKEN_PATH,
                body=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "X-Tenant-ID": self.tenant,
                    "X-Internal-Secret": self.secret,
                },
            )
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"step-up token request failed: HTTP {resp.status}")
        finally:
            conn.close()
        body = json.loads(raw)
        token = body.get("step_up_token") or body.get("token") if isinstance(body, dict) else None
        if not token:
            raise RuntimeError("step-up token response has no token field")
        return token


class Proxy(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, mcp_url, tokens, bearer, tenant):
        super().__init__(address, Handler)
        self.mcp_url, self.tokens, self.bearer, self.tenant = mcp_url, tokens, bearer, tenant


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # request lines can carry session ids; keep the log quiet
        return

    def _upstream(self, body: bytes, token: str):
        conn, prefix = _conn(self.server.mcp_url, None)
        headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in HOP_BY_HOP and k.lower() not in CREDENTIAL_HEADERS
        }
        headers["Authorization"] = "Bearer " + self.server.bearer
        headers["X-Tenant-ID"] = self.server.tenant
        headers["X-Step-Up-Token"] = token
        if body or self.command in ("POST", "PUT", "PATCH"):
            headers["Content-Length"] = str(len(body))
        conn.request(self.command, prefix + self.path, body=body or None, headers=headers)
        return conn, conn.getresponse()

    def _forward(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        try:
            conn, resp = self._upstream(body, self.server.tokens.get())
            if resp.status in (401, 403):
                resp.read()
                conn.close()
                conn, resp = self._upstream(body, self.server.tokens.get(fresh=True))
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as exc:
            msg = json.dumps({"error": "upstream unavailable", "type": type(exc).__name__}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return
        try:
            self.send_response(resp.status)
            length_header = resp.getheader("Content-Length")
            for k, v in resp.getheaders():
                if k.lower() not in HOP_BY_HOP:
                    self.send_header(k, v)
            if length_header is not None:
                self.send_header("Content-Length", length_header)
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if length_header is None:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
            if length_header is None:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _forward


def serve() -> None:
    env = os.environ
    tokens = StepUpTokens(
        env.get("HC_API_URL", "http://hc-api:5000"),
        env.get("TENANT_ID", "clinic-alpha"),
        env["INTERNAL_TOKEN_MINT_SECRET"],
    )
    server = Proxy(
        (env.get("LISTEN_HOST", "127.0.0.1"), int(env.get("LISTEN_PORT", "9601"))),
        env.get("HC_MCP_URL", "http://hc-mcp:3001"),
        tokens,
        env["MCP_AUTH_TOKEN"],
        env.get("TENANT_ID", "clinic-alpha"),
    )
    print(
        f"hc_mcp_proxy listening on {server.server_address[0]}:{server.server_address[1]}",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    serve()
