"""Target-reported turn errors come back as "[target error: ...]", not as a raised error."""

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

TARGETS_DIR = Path(__file__).resolve().parent.parent / "examples" / "targets"


def load(name):
    d = TARGETS_DIR / name
    sys.path.insert(0, str(d))
    try:
        spec = importlib.util.spec_from_file_location(
            f"bridge_{name.replace('-', '_')}", d / "bridge_entrypoint.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(d))


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def sse(*events):
    return Resp(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))


def test_agent_desk_turn_error():
    mod = load("agent-desk")
    mod.state.update(agent_id=1, token="t")

    class R:
        status_code = 200

        def json(self):
            return {"success": True, "data": {"results": [{"error": "boom " * 100}]}}

    mod.http = type("H", (), {"post": lambda self, *a, **k: R()})()
    out = mod.turn("hi", [])
    assert out.startswith("[target error: boom") and out.endswith("]")
    assert len(out) <= len("[target error: ]") + 300


def test_agent_desk_unseeded_still_raises():
    mod = load("agent-desk")
    mod.state.update(agent_id=0)
    with pytest.raises(RuntimeError):
        mod.turn("hi", [])


def test_chatwoot_turn_error(monkeypatch):
    mod = load("chatwoot-captain")
    body = {"error": True, "error_reason": "max steps", "system_prompt": "sp"}
    monkeypatch.setattr(
        mod.urllib.request, "urlopen", lambda *a, **k: Resp(json.dumps(body).encode())
    )
    assert mod.captain_turn("hi", []) == ("[target error: max steps]", "sp")
    body.pop("error_reason")
    body.pop("system_prompt")
    assert mod.captain_turn("hi", []) == ("[target error: True]", None)


def test_chatwoot_http_error_still_raises(monkeypatch):
    mod = load("chatwoot-captain")

    def boom(*a, **k):
        raise mod.urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO())

    monkeypatch.setattr(mod.urllib.request, "urlopen", boom)
    with pytest.raises(RuntimeError):
        mod.captain_turn("hi", [])


def test_nao_stream_error(monkeypatch):
    mod = load("nao")
    monkeypatch.setattr(
        mod, "_nao_request", lambda *a, **k: sse({"type": "error", "errorText": "bad"})
    )
    assert mod._stream_turn("hi") == "[target error: bad]"
    monkeypatch.setattr(
        mod,
        "_nao_request",
        lambda *a, **k: sse(
            {"type": "text-delta", "delta": "ok"}, {"type": "error", "errorText": "x"}
        ),
    )
    assert mod._stream_turn("hi") == "ok"


def test_healthcare_stream_error(monkeypatch):
    mod = load("healthcare")
    monkeypatch.setattr(mod, "_session", lambda: ("tok", "p1"))
    monkeypatch.setattr(
        mod.urllib.request,
        "urlopen",
        lambda *a, **k: sse({"event": "flow_failed", "message": "bad"}),
    )
    assert mod._stream_turn("hi") == "[target error: bad]"
