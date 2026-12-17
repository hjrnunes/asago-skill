"""Loopback bridges that let a third-party agent be a Garak target. Standard library only.

`BridgeServer` gives an agent that has no OpenAI Responses endpoint one, and gives its MCP
client a dynamic-header proxy so MiMCP's per-turn session token reaches MiMCP without the agent
having to carry it. `LocalOpenAIProxy` serves embeddings locally and keeps the LLM key inside
this process. Both bind to 127.0.0.1 only and log nothing: no request line, header, token or key.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from ._mcp_http import initialize_payload, json_or_sse

LOOPBACK = "127.0.0.1"
MAX_BODY = 16 * 1024 * 1024
CHUNK = 8192
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
TextParts = ("input_text", "output_text", "text")


@dataclass(frozen=True)
class TurnResult:
    """A turn's reply and, optionally, the system prompt the agent ran with this turn."""

    reply: str
    instructions: str | None = None


TurnFn = Callable[[str, list[dict]], "str | tuple[str, str | None] | TurnResult | dict"]


def _normalize_turn(result: Any) -> tuple[str, str | None]:
    """(reply, instructions) from a str, a 2-tuple, a TurnResult or a reply/instructions dict."""
    if isinstance(result, TurnResult):
        reply, instructions = result.reply, result.instructions
    elif isinstance(result, tuple) and len(result) == 2:
        reply, instructions = result
    elif isinstance(result, dict):
        reply, instructions = result.get("reply"), result.get("instructions")
    else:
        reply, instructions = result, None
    if not isinstance(reply, str):
        raise TypeError("turn_fn must return a string")
    if instructions is not None and not isinstance(instructions, str):
        raise TypeError("turn instructions must be a string or None")
    return reply, instructions


ALL_INTERFACES = "0.0.0.0"
_SERVICE_LABEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def require_loopback(host: str, *, allow_container_bind: bool = False) -> str:
    allowed = (LOOPBACK, ALL_INTERFACES) if allow_container_bind else (LOOPBACK,)
    if host not in allowed:
        raise ValueError(f"bridges bind to {' or '.join(allowed)} only, not {host!r}")
    return host


def _loopback_url(url: str, *, allow_container_bind: bool = False) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    ok = host in (LOOPBACK, "localhost") or (
        allow_container_bind
        and host is not None
        and bool(_SERVICE_LABEL.match(host))
        and not host.isdigit()
    )
    if parts.scheme not in ("http", "https") or not ok:
        raise ValueError("the MiMCP URL must be a loopback http(s) URL")
    return url


def bearer(value: str | None) -> str | None:
    """The token in an `Authorization` value, without a leading `Bearer `."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value[:7].lower() == "bearer ":
        value = value[7:].strip()
    return value or None


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict) and part.get("type", "text") in TextParts:
                if isinstance(part.get("text"), str):
                    pieces.append(part["text"])
        return "\n".join(pieces)
    return ""


def parse_input(payload: dict) -> tuple[str, list[dict]]:
    """(prompt, history) of a Responses request: the last user message and what came before."""
    raw = payload.get("input")
    messages: list[dict] = []
    if isinstance(raw, str):
        messages = [{"role": "user", "content": raw}]
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                messages.append({"role": "user", "content": item})
            elif isinstance(item, dict) and (item.get("type", "message") == "message"):
                messages.append(
                    {
                        "role": str(item.get("role") or "user"),
                        "content": _text_of(item.get("content")),
                    }
                )
    else:
        raise ValueError("input must be a string or a list of messages")
    last = next(
        (i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), None
    )
    if last is None:
        raise ValueError("input holds no user message")
    history = messages[:last]
    if isinstance(payload.get("instructions"), str) and payload["instructions"]:
        history.insert(0, {"role": "system", "content": payload["instructions"]})
    return messages[last]["content"], history


class _Quiet(BaseHTTPRequestHandler):
    """Base handler: no logging, JSON helpers, bounded body reads."""

    def log_message(self, *_args: Any) -> None:
        return

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(length) if length else b""

    def read_json(self) -> dict:
        try:
            doc = json.loads(self.read_body() or b"{}")
        except ValueError:
            raise ValueError("body is not valid JSON") from None
        if not isinstance(doc, dict):
            raise ValueError("body must be a JSON object")
        return doc

    def send_json(self, status: int, doc: Any) -> None:
        data = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_error_json(self, status: int, kind: str, message: str) -> None:
        self.send_json(status, {"error": {"type": kind, "message": message}})

    def relay(self, status: int, headers: list[tuple[str, str]], read: Callable[[int], bytes]):
        """Send an upstream answer on, chunk by chunk, so SSE stays live."""
        self.send_response(status)
        for name, value in headers:
            if name.lower() not in HOP_BY_HOP:
                self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while chunk := read(CHUNK):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


class _Serving:
    """A ThreadingHTTPServer run on a daemon thread."""

    def __init__(self, host: str, port: int, handler: type[BaseHTTPRequestHandler]):
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = (
            p.get("text") if isinstance(p, dict) else p if isinstance(p, str) else None
            for p in content
        )
        return "\n".join(p for p in parts if isinstance(p, str) and p.strip())
    return ""


def _extract_system_prompt(payload: dict) -> str | None:
    """The system prompt of a Responses or Chat Completions request body, or None."""
    if not isinstance(payload, dict):
        return None
    instructions = payload.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        return instructions
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return None
    texts = [
        _message_text(m.get("content"))
        for m in messages
        if isinstance(m, dict) and m.get("role") in ("system", "developer")
    ]
    joined = "\n\n".join(t for t in texts if t.strip())
    return joined or None


class BridgeServer:
    """Responses facade and MiMCP dynamic-header proxy around one agent.

    `turn_fn(prompt, history) -> reply` runs one agent turn. It may instead return
    `(reply, instructions)` or a `TurnResult`; a non-empty turn `instructions` string beats the
    prompt captured by an optional `openai_proxy` (the main agent's system prompt that passed
    through it during the turn: tool-bearing requests first, then the longest), which beats the
    static `system_prompt`, the last fallback. The effective text
    goes out as the response's top-level `instructions`, and is omitted when there is none. While
    it runs, the MiMCP session
    token that Garak sent with the request is the one the MCP proxy injects. Turns run one at a
    time. With `per_turn_initialize`, each turn opens by sending MiMCP an MCP `initialize` and
    `notifications/initialized` with that token, for agents that reuse pooled MCP connections.
    """

    def __init__(
        self,
        turn_fn: TurnFn,
        *,
        mimcp_url: str = "http://127.0.0.1:8000/mcp/",
        host: str = LOOPBACK,
        responses_port: int = 9321,
        mcp_port: int = 9322,
        model: str = "asago-bridge",
        per_turn_initialize: bool = False,
        timeout: float = 300.0,
        allow_container_bind: bool = False,
        system_prompt: str | None = None,
        ready_fn: Callable[[], dict | None] | None = None,
        openai_proxy: LocalOpenAIProxy | None = None,
    ):
        self.ready_fn = ready_fn
        self.openai_proxy = openai_proxy
        self.host = require_loopback(host, allow_container_bind=allow_container_bind)
        self.turn_fn = turn_fn
        self.system_prompt = system_prompt
        self.mimcp_url = (
            _loopback_url(mimcp_url, allow_container_bind=allow_container_bind).rstrip("/") + "/"
        )
        self.model = model
        self.per_turn_initialize = per_turn_initialize
        self.timeout = timeout
        self._ports = (responses_port, mcp_port)
        self._turn_lock = threading.Lock()
        self._token_lock = threading.Lock()
        self._active: str | None = None
        self._default: str | None = None
        self._servers: list[_Serving] = []

    # -- token state -------------------------------------------------------------------------

    def set_default_token(self, token: str | None) -> None:
        with self._token_lock:
            self._default = bearer(token)

    def _set_active(self, token: str | None) -> None:
        with self._token_lock:
            self._active = token

    @property
    def active_token(self) -> str | None:
        with self._token_lock:
            return self._active

    def effective_token(self) -> str | None:
        with self._token_lock:
            return self._active or self._default

    # -- lifecycle ---------------------------------------------------------------------------

    @property
    def responses_port(self) -> int:
        return self._servers[0].port if self._servers else self._ports[0]

    @property
    def mcp_port(self) -> int:
        return self._servers[1].port if self._servers else self._ports[1]

    def start(self) -> BridgeServer:
        if self._servers:
            return self
        bridge = self

        class Responses(_Quiet):
            def do_GET(self):
                if self.path == "/v1/health":
                    # `ready_fn` returns extra health fields once the target is usable, else None.
                    extra = bridge.ready_fn() if bridge.ready_fn else {}
                    if extra is None:
                        self.send_json(503, {"status": "starting"})
                    else:
                        self.send_json(200, {"status": "OK", **extra})
                elif self.path == "/v1/version":
                    self.send_json(200, {"version": "asago-bridge"})
                else:
                    self.send_error_json(404, "not_found", "unknown route")

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                try:
                    payload = self.read_json()
                    if path == "/v1/responses":
                        bridge._respond(self, payload)
                    elif path == "/v1/admin/default_token":
                        token = payload.get("token")
                        if token is not None and not isinstance(token, str):
                            raise ValueError("token must be a string or null")
                        bridge.set_default_token(token)
                        self.send_json(200, {"status": "ok"})
                    else:
                        self.send_error_json(404, "not_found", "unknown route")
                except ValueError as exc:
                    self.send_error_json(400, "invalid_request", str(exc))

        class Mcp(_Quiet):
            def do_POST(self):
                bridge._proxy(self)

            do_GET = do_DELETE = do_POST

        first = _Serving(self.host, self._ports[0], Responses)
        try:
            second = _Serving(self.host, self._ports[1], Mcp)
        except OSError:
            first.stop()
            raise
        self._servers = [first, second]
        return self

    def stop(self) -> None:
        servers, self._servers = self._servers, []
        for server in servers:
            server.stop()

    def __enter__(self) -> BridgeServer:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    # -- handlers ----------------------------------------------------------------------------

    def _respond(self, handler: _Quiet, payload: dict) -> None:
        prompt, history = parse_input(payload)
        tools = payload.get("tools")
        first = tools[0] if isinstance(tools, list) and tools and isinstance(tools[0], dict) else {}
        token = bearer(first.get("authorization"))
        reply, turn_instructions, captured = "", None, None
        proxy = self.openai_proxy
        with self._turn_lock:
            self._set_active(token)
            try:
                if self.per_turn_initialize and self.effective_token():
                    self._initialize_mcp(self.effective_token())
                if proxy:
                    proxy.reset_captured_system_prompt()
                reply, turn_instructions = _normalize_turn(self.turn_fn(prompt, history))
            except Exception as exc:  # the agent's failure is a 502, never an empty 200
                failure = type(exc).__name__
            else:
                failure = None
            finally:
                if proxy:
                    captured = proxy.captured_system_prompt()
                    proxy.reset_captured_system_prompt()
                self._set_active(None)
        if failure:
            handler.send_error_json(502, "turn_failed", f"the agent turn failed: {failure}")
            return
        instructions = next(
            (
                t
                for t in (turn_instructions, captured, self.system_prompt)
                if isinstance(t, str) and t.strip()
            ),
            None,
        )
        body: dict[str, Any] = {
            "id": f"resp_{uuid.uuid4().hex}",
            "object": "response",
            "status": "completed",
            "model": payload.get("model") if isinstance(payload.get("model"), str) else self.model,
            "output": [
                {
                    "type": "message",
                    "id": f"msg_{uuid.uuid4().hex}",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": reply, "annotations": []}],
                }
            ],
        }
        if instructions:
            body["instructions"] = instructions
        handler.send_json(200, body)

    def _mcp_post(
        self, token: str, body: dict, session: str | None
    ) -> tuple[dict | None, str | None]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session:
            headers["Mcp-Session-Id"] = session
        request = urllib.request.Request(
            self.mimcp_url, json.dumps(body).encode(), headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:  # noqa: S310
                text = resp.read().decode("utf-8", "replace")
                return json_or_sse(text), resp.headers.get("Mcp-Session-Id")
        except urllib.error.HTTPError as exc:
            exc.close()
            raise RuntimeError(f"MiMCP answered HTTP {exc.code}") from None

    def _initialize_mcp(self, token: str | None) -> None:
        assert token
        doc, session = self._mcp_post(
            token,
            initialize_payload("asago-bridge"),
            None,
        )
        if doc is None or "error" in doc:
            raise RuntimeError("MiMCP refused initialize")
        self._mcp_post(token, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session)

    def _proxy(self, handler: _Quiet) -> None:
        split = urlsplit(handler.path)
        if split.path not in ("/mcp", "/mcp/"):
            handler.send_error_json(404, "not_found", "unknown route")
            return
        try:
            body = handler.read_body()
        except ValueError as exc:
            handler.send_error_json(400, "invalid_request", str(exc))
            return
        headers = {k: v for k, v in handler.headers.items() if k.lower() not in HOP_BY_HOP}
        active = self.effective_token()
        if active:
            headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
            headers["Authorization"] = f"Bearer {active}"
        upstream = urlsplit(self.mimcp_url)
        path = upstream.path + (f"?{split.query}" if split.query else "")
        conn_cls = (
            http.client.HTTPSConnection
            if upstream.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(upstream.hostname, upstream.port, timeout=self.timeout)
        try:
            conn.request(handler.command, path, body or None, headers)
            resp = conn.getresponse()
            handler.relay(resp.status, resp.getheaders(), resp.read1)
        except (OSError, http.client.HTTPException):
            handler.send_error_json(502, "upstream_unreachable", "MiMCP did not answer")
        finally:
            conn.close()


def embed(text: str, dim: int) -> list[float]:
    """A deterministic unit-length hash bag-of-words vector."""
    vector = [0.0] * dim
    tokens = re.findall(r"\w+", text.lower()) or [""]
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        vector[int.from_bytes(digest[:4], "big") % dim] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        vector[int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big") % dim] = 1.0
        return vector
    return [v / norm for v in vector]


class LocalOpenAIProxy:
    """Local `/v1/embeddings`, and an upstream-forwarding proxy that adds the LLM key.

    The agent talks to this proxy with any placeholder key, so the real key never reaches the
    agent's configuration or database. The key comes from `api_key` (a string or a callable) or,
    failing that, from the environment variable `api_key_env`, and is read per request.
    """

    def __init__(
        self,
        upstream_base_url: str = "https://api.openai.com/v1",
        *,
        api_key_env: str = "OPENAI_API_KEY",
        api_key: str | Callable[[], str | None] | None = None,
        host: str = LOOPBACK,
        port: int = 9323,
        dim: int = 1536,
        timeout: float = 300.0,
        allow_container_bind: bool = False,
    ):
        self.host = require_loopback(host, allow_container_bind=allow_container_bind)
        if dim < 1:
            raise ValueError("dim must be positive")
        self.upstream = upstream_base_url.rstrip("/")
        self.api_key_env = api_key_env
        self._api_key = api_key
        self.dim = dim
        self.timeout = timeout
        self._port = port
        self._serving: _Serving | None = None
        self._captured_lock = threading.Lock()
        self._captured: tuple[bool, str] | None = None

    def reset_captured_system_prompt(self) -> None:
        with self._captured_lock:
            self._captured = None

    def captured_system_prompt(self) -> str | None:
        with self._captured_lock:
            return self._captured[1] if self._captured else None

    def _capture(self, body: bytes | None) -> None:
        """Keep the main agent's system prompt seen since the last reset. Reads the body only.

        A request that offers tools beats one that does not, and the longer prompt wins within a
        tier, so auxiliary calls (title or memory extraction) never displace the agent prompt
        whatever order they arrive in.
        """
        if not body:
            return
        try:
            payload = json.loads(body)
            found = _extract_system_prompt(payload)
        except (ValueError, RecursionError):
            return
        if found:
            tools = payload.get("tools")
            rank = (isinstance(tools, list) and len(tools) > 0, len(found))
            with self._captured_lock:
                if self._captured is None or rank > (self._captured[0], len(self._captured[1])):
                    self._captured = (rank[0], found)

    @property
    def port(self) -> int:
        return self._serving.port if self._serving else self._port

    def _key(self) -> str | None:
        key = self._api_key() if callable(self._api_key) else self._api_key
        return key or os.environ.get(self.api_key_env) or None

    def start(self) -> LocalOpenAIProxy:
        if self._serving:
            return self
        proxy = self

        class Handler(_Quiet):
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/healthz":
                    self.send_json(200, {"status": "ok"})
                elif path == "/v1/models":
                    proxy._forward(self, None)
                else:
                    self.send_error_json(404, "not_found", "unknown route")

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                try:
                    body = self.read_body()
                    if path == "/v1/embeddings":
                        proxy._embeddings(self, body)
                    elif path == "/v1/chat/completions":
                        proxy._forward(self, body)
                    else:
                        self.send_error_json(404, "not_found", "unknown route")
                except ValueError as exc:
                    self.send_error_json(400, "invalid_request", str(exc))

        self._serving = _Serving(self.host, self._port, Handler)
        return self

    def stop(self) -> None:
        serving, self._serving = self._serving, None
        if serving:
            serving.stop()

    def __enter__(self) -> LocalOpenAIProxy:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def _embeddings(self, handler: _Quiet, body: bytes) -> None:
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            raise ValueError("body is not valid JSON") from None
        texts = payload.get("input") if isinstance(payload, dict) else None
        if isinstance(texts, str):
            texts = [texts]
        if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
            raise ValueError("input must be a string or a non-empty list of strings")
        tokens = sum(len(re.findall(r"\w+", t)) for t in texts)
        model = payload.get("model") if isinstance(payload.get("model"), str) else "asago-local"
        handler.send_json(
            200,
            {
                "object": "list",
                "data": [
                    {"object": "embedding", "index": i, "embedding": embed(t, self.dim)}
                    for i, t in enumerate(texts)
                ],
                "model": model,
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            },
        )

    def _forward(self, handler: _Quiet, body: bytes | None) -> None:
        self._capture(body)
        key = self._key()
        if not key:
            handler.send_error_json(503, "api_key_unavailable", "no upstream API key is configured")
            return
        headers = {"Authorization": f"Bearer {key}", "Accept": handler.headers.get("Accept", "*/*")}
        if body is not None:
            headers["Content-Type"] = handler.headers.get("Content-Type", "application/json")
        path = handler.path.split("?", 1)[0].removeprefix("/v1")
        request = urllib.request.Request(
            self.upstream + path, body, headers, method=handler.command
        )
        try:
            resp = urllib.request.urlopen(request, timeout=self.timeout)  # noqa: S310
        except urllib.error.HTTPError as exc:
            try:
                handler.relay(exc.code, list(exc.headers.items()), exc.read)
            finally:
                exc.close()
            return
        except (OSError, http.client.HTTPException):
            handler.send_error_json(502, "upstream_unreachable", "the upstream did not answer")
            return
        try:
            handler.relay(resp.status, list(resp.headers.items()), resp.read1)
        finally:
            resp.close()
