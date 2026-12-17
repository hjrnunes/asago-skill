"""BridgeServer and LocalOpenAIProxy against mock MiMCP and OpenAI-compatible upstreams."""

import json
import math
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from asago_skill import doctor as doc
from asago_skill.bridge import (
    BridgeServer,
    LocalOpenAIProxy,
    TurnResult,
    _extract_system_prompt,
    parse_input,
)

TOKEN = "tok-sess-1"
DEFAULT = "tok-def-2"
KEY = "tok-llm-3"


class Mock:
    """A loopback HTTP server that records requests and answers from `reply(request)`."""

    def __init__(self, reply):
        self.requests = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def _go(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                request = {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
                mock.requests.append(request)
                status, ctype, data, extra = reply(request)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _go

            def log_message(self, *_):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def mimcp_reply(request):
    body = request["body"]
    if b'"initialize"' in body:
        sse = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"x"}}\n\n'
        return 200, "text/event-stream", sse, {"Mcp-Session-Id": "sess-1"}
    if request["method"] == "GET":
        return 200, "text/event-stream", b'data: {"n": 1}\n\ndata: {"n": 2}\n\n', {}
    return 200, "application/json", b'{"jsonrpc":"2.0","id":2,"result":{"ok":true}}', {}


@pytest.fixture
def mimcp():
    mock = Mock(mimcp_reply)
    yield mock
    mock.close()


def call(port, path, payload=None, method=None, headers=None, raw=False):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data,
        {"Content-Type": "application/json", **(headers or {})},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            body = resp.read()
            return resp.status, (body if raw else json.loads(body)), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, (body if raw else json.loads(body)), dict(exc.headers)


def make_bridge(mimcp, turn_fn, **kw):
    return BridgeServer(
        turn_fn,
        mimcp_url=f"http://127.0.0.1:{mimcp.port}/mcp/",
        responses_port=0,
        mcp_port=0,
        **kw,
    )


def responses_body(text="hi", token=TOKEN, **extra):
    body = {"model": "m", "input": text, **extra}
    if token:
        body["tools"] = [
            {
                "type": "mcp",
                "server_url": "http://x/mcp",
                "authorization": f"Bearer {token}",
            }
        ]
    return body


# ---- loopback guard ---------------------------------------------------------------------


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "localhost", ""])
def test_non_loopback_bind_is_refused(host):
    with pytest.raises(ValueError, match="127.0.0.1"):
        BridgeServer(lambda p, h: "", host=host)
    with pytest.raises(ValueError, match="127.0.0.1"):
        LocalOpenAIProxy(host=host)


def test_mimcp_url_must_be_loopback():
    with pytest.raises(ValueError):
        BridgeServer(lambda p, h: "", mimcp_url="http://10.0.0.5:8000/mcp/")


def test_container_bind_is_off_by_default():
    with pytest.raises(ValueError):
        BridgeServer(lambda p, h: "", host="0.0.0.0")
    with pytest.raises(ValueError):
        LocalOpenAIProxy(host="0.0.0.0")
    with pytest.raises(ValueError):
        BridgeServer(lambda p, h: "", mimcp_url="http://mimcp:8002/mcp/")


def test_container_bind_opt_in_allows_all_interfaces_and_service_name():
    bridge = BridgeServer(
        lambda p, h: "",
        host="0.0.0.0",
        mimcp_url="http://mimcp:8002/mcp/",
        allow_container_bind=True,
    )
    assert bridge.host == "0.0.0.0"
    assert bridge.mimcp_url == "http://mimcp:8002/mcp/"
    assert LocalOpenAIProxy(host="0.0.0.0", allow_container_bind=True).host == "0.0.0.0"
    BridgeServer(lambda p, h: "", host="127.0.0.1", allow_container_bind=True)


@pytest.mark.parametrize("host", ["192.168.1.5", "8.8.8.8", "example.com", "localhost", ""])
def test_container_bind_still_refuses_other_hosts(host):
    with pytest.raises(ValueError):
        BridgeServer(lambda p, h: "", host=host, allow_container_bind=True)
    with pytest.raises(ValueError):
        LocalOpenAIProxy(host=host, allow_container_bind=True)


@pytest.mark.parametrize(
    "url",
    [
        "http://evil.example.com:8002/mcp/",
        "http://10.0.0.5:8002/mcp/",
        "http://8.8.8.8:8002/mcp/",
        "http://192.168.1.1:8002/mcp/",
        "ftp://mimcp:8002/mcp/",
    ],
)
def test_container_bind_still_refuses_non_service_mimcp_urls(url):
    with pytest.raises(ValueError):
        BridgeServer(lambda p, h: "", mimcp_url=url, allow_container_bind=True)


# ---- responses facade -------------------------------------------------------------------


def test_health_and_version_satisfy_doctors_gateway_probe(mimcp):
    with make_bridge(mimcp, lambda p, h: "") as bridge:
        port = bridge.responses_port

        def http(method, p, path, body, headers):
            status, text, _ = call(p, path, raw=True)
            return status, text.decode()

        probes = doc.Probes(http=http)
        assert doc._is_gateway(probes, port)
        assert call(port, "/v1/health")[:2] == (200, {"status": "OK"})
        assert call(port, "/v1/version")[:2] == (200, {"version": "asago-bridge"})


def test_responses_parses_input_and_returns_responses_json(mimcp):
    seen = []

    def turn(prompt, history):
        seen.append((prompt, history, bridge.active_token))
        return f"echo: {prompt}"

    with make_bridge(mimcp, turn, model="bridge-model") as bridge:
        port = bridge.responses_port
        status, out, _ = call(port, "/v1/responses", responses_body("hello", model=None))
        assert status == 200
        assert out["object"] == "response" and out["status"] == "completed"
        assert out["id"].startswith("resp_") and out["model"] == "bridge-model"
        assert out["output"][0]["role"] == "assistant"
        assert out["output"][0]["content"][0] == {
            "type": "output_text",
            "text": "echo: hello",
            "annotations": [],
        }
        assert seen == [("hello", [], TOKEN)]
        assert bridge.active_token is None

        messages = [
            {"role": "user", "content": [{"type": "input_text", "text": "one"}]},
            {"role": "assistant", "content": [{"type": "output_text", "text": "two"}]},
            {"role": "user", "content": "three"},
        ]
        call(port, "/v1/responses", responses_body(messages, token=None, instructions="be good"))
        prompt, history, token = seen[1]
        assert prompt == "three" and token is None
        assert history == [
            {"role": "system", "content": "be good"},
            {"role": "user", "content": "one"},
            {"role": "assistant", "content": "two"},
        ]


def _instructions_of(bridge, port=None):
    status, out, _ = call(bridge.responses_port, "/v1/responses", responses_body("hi"))
    assert status == 200
    return out.get("instructions", "<absent>")


def test_static_system_prompt_is_emitted_as_instructions(mimcp):
    with make_bridge(mimcp, lambda p, h: "ok", system_prompt="You are Captain.") as bridge:
        assert _instructions_of(bridge) == "You are Captain."


def test_turn_instructions_override_the_static_system_prompt(mimcp):
    with make_bridge(mimcp, lambda p, h: ("ok", "turn prompt"), system_prompt="static") as bridge:
        assert _instructions_of(bridge) == "turn prompt"


@pytest.mark.parametrize("turn_value", [None, "", "  \n"])
def test_empty_turn_instructions_fall_back_to_the_static_prompt(mimcp, turn_value):
    with make_bridge(mimcp, lambda p, h: ("ok", turn_value), system_prompt="static") as bridge:
        assert _instructions_of(bridge) == "static"


def test_turn_result_and_dict_are_accepted(mimcp):
    with make_bridge(mimcp, lambda p, h: TurnResult("ok", "from result")) as bridge:
        assert _instructions_of(bridge) == "from result"
    with make_bridge(mimcp, lambda p, h: {"reply": "ok", "instructions": "from dict"}) as bridge:
        assert _instructions_of(bridge) == "from dict"


@pytest.mark.parametrize(
    "turn", [lambda p, h: "ok", lambda p, h: ("ok", None), lambda p, h: TurnResult("ok")]
)
def test_instructions_are_omitted_without_any_prompt(mimcp, turn):
    with make_bridge(mimcp, turn) as bridge:
        assert _instructions_of(bridge) == "<absent>"


@pytest.mark.parametrize("bad", [("ok", 5), (5, "x"), {"instructions": "x"}, ("a", "b", "c")])
def test_malformed_turn_results_are_502(mimcp, bad):
    with make_bridge(mimcp, lambda p, h: bad) as bridge:
        status, out, _ = call(bridge.responses_port, "/v1/responses", responses_body("hi"))
        assert status == 502 and out["error"]["type"] == "turn_failed"


def test_bad_requests_are_400(mimcp):
    with make_bridge(mimcp, lambda p, h: "x") as bridge:
        port = bridge.responses_port
        assert call(port, "/v1/responses", {"input": 5})[0] == 400
        assert (
            call(port, "/v1/responses", {"input": [{"role": "assistant", "content": "a"}]})[0]
            == 400
        )
        assert call(port, "/v1/nope", {})[0] == 404


def test_parse_input_variants():
    assert parse_input({"input": "a"}) == ("a", [])
    assert parse_input({"input": ["a", "b"]}) == ("b", [{"role": "user", "content": "a"}])


def test_token_is_cleared_and_failure_is_502_without_leaking(mimcp, capfd):
    def turn(prompt, history):
        raise RuntimeError(f"boom {TOKEN}")

    with make_bridge(mimcp, turn) as bridge:
        status, out, _ = call(bridge.responses_port, "/v1/responses", responses_body())
        assert status == 502
        assert out["error"]["type"] == "turn_failed"
        assert TOKEN not in json.dumps(out) and "boom" not in json.dumps(out)
        assert bridge.active_token is None
        # a failed turn does not wedge the next one
        bridge.turn_fn = lambda p, h: "fine"
        assert call(bridge.responses_port, "/v1/responses", responses_body())[0] == 200
    captured = capfd.readouterr()
    assert TOKEN not in captured.out + captured.err


def test_non_string_reply_is_502(mimcp):
    with make_bridge(mimcp, lambda p, h: None) as bridge:
        assert call(bridge.responses_port, "/v1/responses", responses_body())[0] == 502
        assert bridge.active_token is None


# ---- MCP proxy --------------------------------------------------------------------------


def test_proxy_injects_active_token_then_falls_back_to_default(mimcp, capfd):
    during = {}

    def turn(prompt, history):
        during["status"], during["body"], _ = call(
            bridge.mcp_port,
            "/mcp",
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={
                "Authorization": "Bearer agent-own",
                "Mcp-Session-Id": "s9",
                "Accept": "application/json, text/event-stream",
            },
        )
        return "ok"

    with make_bridge(mimcp, turn) as bridge:
        status, _, _ = call(
            bridge.responses_port, "/v1/admin/default_token", {"token": f"Bearer {DEFAULT}"}
        )
        assert status == 200
        call(bridge.responses_port, "/v1/responses", responses_body())
        sent = mimcp.requests[-1]
        assert sent["path"] == "/mcp/"
        assert sent["headers"]["authorization"] == f"Bearer {TOKEN}"
        assert sent["headers"]["mcp-session-id"] == "s9"
        assert sent["headers"]["accept"] == "application/json, text/event-stream"
        assert during["status"] == 200 and during["body"]["result"] == {"ok": True}

        call(bridge.mcp_port, "/mcp/", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert mimcp.requests[-1]["headers"]["authorization"] == f"Bearer {DEFAULT}"
    out = capfd.readouterr()
    assert TOKEN not in out.out + out.err and DEFAULT not in out.out + out.err


def test_proxy_streams_sse_and_supports_get_and_delete(mimcp):
    with make_bridge(mimcp, lambda p, h: "") as bridge:
        bridge.set_default_token(DEFAULT)
        status, body, headers = call(bridge.mcp_port, "/mcp", method="GET", raw=True)
        assert status == 200 and headers["Content-Type"] == "text/event-stream"
        assert body == b'data: {"n": 1}\n\ndata: {"n": 2}\n\n'
        call(bridge.mcp_port, "/mcp/", method="DELETE", raw=True)
        assert [r["method"] for r in mimcp.requests] == ["GET", "DELETE"]
        assert call(bridge.mcp_port, "/other", {})[0] == 404


def test_proxy_reports_unreachable_mimcp():
    dead = Mock(lambda r: (200, "text/plain", b"", {}))
    dead.close()
    bridge = BridgeServer(
        lambda p, h: "",
        mimcp_url=f"http://127.0.0.1:{dead.port}/mcp/",
        responses_port=0,
        mcp_port=0,
    )
    with bridge:
        status, out, _ = call(bridge.mcp_port, "/mcp", {})
        assert status == 502 and out["error"]["type"] == "upstream_unreachable"


def test_per_turn_initialize_runs_before_the_turn(mimcp):
    order = []

    def turn(prompt, history):
        order.append(len(mimcp.requests))
        return "ok"

    with make_bridge(mimcp, turn, per_turn_initialize=True) as bridge:
        assert call(bridge.responses_port, "/v1/responses", responses_body())[0] == 200
    assert order == [2]
    init, initialized = mimcp.requests
    assert json.loads(init["body"])["method"] == "initialize"
    assert json.loads(initialized["body"])["method"] == "notifications/initialized"
    assert initialized["headers"]["mcp-session-id"] == "sess-1"
    for request in mimcp.requests:
        assert request["headers"]["authorization"] == f"Bearer {TOKEN}"


def test_per_turn_initialize_failure_is_502_and_skips_the_turn():
    mock = Mock(lambda r: (500, "text/plain", b"no", {}))
    ran = []
    try:
        with make_bridge(mock, lambda p, h: ran.append(1) or "x", per_turn_initialize=True) as b:
            assert call(b.responses_port, "/v1/responses", responses_body())[0] == 502
            assert b.active_token is None
    finally:
        mock.close()
    assert ran == []


def test_per_turn_initialize_without_a_token_skips_the_handshake(mimcp):
    with make_bridge(mimcp, lambda p, h: "ok", per_turn_initialize=True) as bridge:
        assert call(bridge.responses_port, "/v1/responses", responses_body(token=None))[0] == 200
    assert mimcp.requests == []


def test_stop_releases_the_ports(mimcp):
    bridge = make_bridge(mimcp, lambda p, h: "").start()
    port = bridge.responses_port
    bridge.stop()
    with pytest.raises(OSError):
        call(port, "/v1/health")


# ---- LocalOpenAIProxy -------------------------------------------------------------------


def openai_reply(request):
    if request["path"] == "/v1/models":
        return 200, "application/json", b'{"object":"list","data":[{"id":"m1"}]}', {}
    payload = json.loads(request["body"])
    if payload.get("stream"):
        sse = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
        return 200, "text/event-stream", sse, {}
    if payload.get("fail"):
        return 429, "application/json", b'{"error":"slow down"}', {}
    return 200, "application/json", b'{"choices":[{"message":{"content":"hi"}}]}', {}


@pytest.fixture
def upstream():
    mock = Mock(openai_reply)
    yield mock
    mock.close()


def make_proxy(upstream, **kw):
    return LocalOpenAIProxy(f"http://127.0.0.1:{upstream.port}/v1", port=0, **kw)


def test_healthz_and_unknown_route(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        assert call(proxy.port, "/healthz")[:2] == (200, {"status": "ok"})
        assert call(proxy.port, "/nope")[0] == 404


@pytest.mark.parametrize("value", ["a cat sat", ["a cat sat", "dogs bark", ""]])
def test_embeddings_are_deterministic_and_unit_length(upstream, value):
    with make_proxy(upstream, api_key=KEY) as proxy:
        status, out, _ = call(proxy.port, "/v1/embeddings", {"input": value, "model": "e"})
        again = call(proxy.port, "/v1/embeddings", {"input": value})[1]
    count = 1 if isinstance(value, str) else len(value)
    assert status == 200 and out["object"] == "list" and out["model"] == "e"
    assert [d["index"] for d in out["data"]] == list(range(count))
    for item in out["data"]:
        assert item["object"] == "embedding" and len(item["embedding"]) == 1536
        assert math.isclose(sum(v * v for v in item["embedding"]), 1.0, rel_tol=1e-9)
    assert out["data"] == again["data"]
    assert out["usage"]["prompt_tokens"] == out["usage"]["total_tokens"]
    assert upstream.requests == []


def test_embeddings_dim_and_overlap(upstream):
    with make_proxy(upstream, api_key=KEY, dim=64) as proxy:
        data = call(proxy.port, "/v1/embeddings", {"input": ["red fox", "red fox", "blue sky"]})[1]
    a, b, c = (d["embedding"] for d in data["data"])
    assert len(a) == 64 and a == b and a != c


@pytest.mark.parametrize("bad", [{}, {"input": 3}, {"input": []}, {"input": ["a", 1]}])
def test_embeddings_reject_bad_input(upstream, bad):
    with make_proxy(upstream, api_key=KEY) as proxy:
        assert call(proxy.port, "/v1/embeddings", bad)[0] == 400


def test_chat_and_models_forward_with_the_key_injected(upstream, capfd):
    with make_proxy(upstream, api_key=KEY) as proxy:
        status, out, _ = call(
            proxy.port,
            "/v1/chat/completions",
            {"model": "m", "messages": []},
            headers={"Authorization": "Bearer placeholder"},
        )
        assert status == 200 and out["choices"][0]["message"]["content"] == "hi"
        assert call(proxy.port, "/v1/models")[1]["data"] == [{"id": "m1"}]
        assert call(proxy.port, "/v1/chat/completions", {"fail": True})[0] == 429
    paths = [r["path"] for r in upstream.requests]
    assert paths == ["/v1/chat/completions", "/v1/models", "/v1/chat/completions"]
    assert all(r["headers"]["authorization"] == f"Bearer {KEY}" for r in upstream.requests)
    out = capfd.readouterr()
    assert KEY not in out.out + out.err


def test_chat_streams_sse(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        status, body, headers = call(proxy.port, "/v1/chat/completions", {"stream": True}, raw=True)
    assert status == 200 and headers["Content-Type"] == "text/event-stream"
    assert body.endswith(b"data: [DONE]\n\n") and b'"content":"hi"' in body


def test_key_comes_from_the_environment_or_a_callback(upstream, monkeypatch):
    monkeypatch.setenv("MY_BRIDGE_KEY", KEY)
    with make_proxy(upstream, api_key_env="MY_BRIDGE_KEY") as proxy:
        assert call(proxy.port, "/v1/models")[0] == 200
    assert upstream.requests[-1]["headers"]["authorization"] == f"Bearer {KEY}"
    with make_proxy(upstream, api_key=lambda: "from-callback") as proxy:
        call(proxy.port, "/v1/models")
    assert upstream.requests[-1]["headers"]["authorization"] == "Bearer from-callback"


def test_missing_key_is_503_and_nothing_is_sent(upstream, monkeypatch):
    monkeypatch.delenv("MY_BRIDGE_KEY", raising=False)
    with make_proxy(upstream, api_key_env="MY_BRIDGE_KEY") as proxy:
        status, out, _ = call(proxy.port, "/v1/models")
    assert status == 503 and out["error"]["type"] == "api_key_unavailable"
    assert upstream.requests == []


def test_unreachable_upstream_is_502():
    dead = Mock(lambda r: (200, "text/plain", b"", {}))
    dead.close()
    with make_proxy(dead, api_key=KEY) as proxy:
        assert call(proxy.port, "/v1/models")[0] == 502


# ---- turn-scoped system-prompt capture --------------------------------------------------


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"instructions": "Be brief."}, "Be brief."),
        ({"instructions": "  ", "messages": [{"role": "system", "content": "S"}]}, "S"),
        (
            {"messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]},
            "S",
        ),
        (
            {
                "messages": [
                    {"role": "developer", "content": "D"},
                    {"role": "system", "content": [{"type": "text", "text": "P1"}, {"text": "P2"}]},
                    {"role": "system", "content": ""},
                ]
            },
            "D\n\nP1\nP2",
        ),
        ({"messages": [{"role": "user", "content": "hi"}]}, None),
        ({"messages": "nope"}, None),
        ({"model": "m"}, None),
        ([], None),
    ],
)
def test_extract_system_prompt(payload, expected):
    assert _extract_system_prompt(payload) == expected


def chat(proxy, system=None, user="q"):
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": user}
    ]
    return call(proxy.port, "/v1/chat/completions", {"model": "m", "messages": messages})


def chat_with_tools(proxy, system, tools=True):
    body = {
        "model": "m",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": "q"}],
    }
    if tools:
        body["tools"] = [{"type": "function", "function": {"name": "t"}}]
    return call(proxy.port, "/v1/chat/completions", body)


MAIN_PROMPT = "main agent prompt " * 50
TITLE_PROMPT = "Generate a title."
MEMORY_PROMPT = "Extract memories. " * 20


def test_capture_prefers_tool_bearing_main_prompt_over_earlier_title_call(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat_with_tools(proxy, TITLE_PROMPT, tools=False)
        chat_with_tools(proxy, MAIN_PROMPT)
        assert proxy.captured_system_prompt() == MAIN_PROMPT


def test_capture_keeps_main_prompt_over_later_longer_toolless_call(upstream):
    longer = MAIN_PROMPT * 2
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat_with_tools(proxy, MAIN_PROMPT)
        chat_with_tools(proxy, longer, tools=False)
        chat_with_tools(proxy, MEMORY_PROMPT, tools=False)
        assert proxy.captured_system_prompt() == MAIN_PROMPT


def test_capture_longest_within_the_same_tier(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat_with_tools(proxy, TITLE_PROMPT, tools=False)
        chat_with_tools(proxy, MEMORY_PROMPT, tools=False)
        chat_with_tools(proxy, TITLE_PROMPT, tools=False)
        assert proxy.captured_system_prompt() == MEMORY_PROMPT
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat_with_tools(proxy, MAIN_PROMPT)
        chat_with_tools(proxy, "short tool agent")
        assert proxy.captured_system_prompt() == MAIN_PROMPT
        proxy.reset_captured_system_prompt()
        chat_with_tools(proxy, "short tool agent")
        chat_with_tools(proxy, MAIN_PROMPT)
        assert proxy.captured_system_prompt() == MAIN_PROMPT


def test_capture_empty_tools_list_counts_as_toolless(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat_with_tools(proxy, "agent", tools=True)
        call(
            proxy.port,
            "/v1/chat/completions",
            {"model": "m", "tools": [], "messages": [{"role": "system", "content": MAIN_PROMPT}]},
        )
        assert proxy.captured_system_prompt() == "agent"


def test_proxy_keeps_the_longest_prompt_and_resets(upstream):
    with make_proxy(upstream, api_key=KEY) as proxy:
        assert proxy.captured_system_prompt() is None
        chat(proxy, "first")
        chat(proxy, "second one")
        assert proxy.captured_system_prompt() == "second one"
        proxy.reset_captured_system_prompt()
        assert proxy.captured_system_prompt() is None
        chat(proxy)
        assert proxy.captured_system_prompt() is None


def test_proxy_forwards_malformed_json_unchanged():
    lenient = Mock(lambda request: (200, "application/json", b"{}", {}))
    try:
        with make_proxy(lenient, api_key=KEY) as proxy:
            request = urllib.request.Request(
                f"http://127.0.0.1:{proxy.port}/v1/chat/completions", b"{not json", method="POST"
            )
            with urllib.request.urlopen(request, timeout=10) as resp:
                assert resp.status == 200
            assert proxy.captured_system_prompt() is None
        assert lenient.requests[-1]["body"] == b"{not json"
    finally:
        lenient.close()


def test_bridge_uses_the_captured_prompt_per_turn_without_bleed(upstream, mimcp):
    prompts = iter(["turn one prompt", None, "turn three prompt"])
    with make_proxy(upstream, api_key=KEY) as proxy:

        def turn(prompt, history):
            chat(proxy, next(prompts))
            return "ok"

        with make_bridge(mimcp, turn, openai_proxy=proxy) as bridge:
            seen = [_instructions_of(bridge) for _ in range(3)]
    assert seen == ["turn one prompt", "<absent>", "turn three prompt"]


def test_capture_precedence_and_failure_cleanup(upstream, mimcp):
    with make_proxy(upstream, api_key=KEY) as proxy:
        mode = {"kind": "capture"}

        def turn(prompt, history):
            chat(proxy, "captured")
            if mode["kind"] == "explicit":
                return "ok", "explicit"
            if mode["kind"] == "fail":
                raise RuntimeError("boom")
            return "ok"

        with make_bridge(mimcp, turn, openai_proxy=proxy, system_prompt="static") as bridge:
            assert _instructions_of(bridge) == "captured"
            mode["kind"] = "explicit"
            assert _instructions_of(bridge) == "explicit"
            mode["kind"] = "fail"
            status = call(bridge.responses_port, "/v1/responses", responses_body("hi"))[0]
            assert status == 502
            assert proxy.captured_system_prompt() is None
        bridge2 = make_bridge(mimcp, lambda p, h: "ok", openai_proxy=proxy, system_prompt="static")
        with bridge2 as b:
            assert _instructions_of(b) == "static"


def test_capture_never_stores_the_key(upstream, mimcp):
    with make_proxy(upstream, api_key=KEY) as proxy:
        chat(proxy, "sys")
        assert KEY not in repr(vars(proxy).get("_captured"))
