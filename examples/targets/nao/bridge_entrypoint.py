"""Run the nao_ops MCP server, the asago bridge and the local OpenAI proxy for nao.

  :9501  nao_ops MCP server (child process)
  :9521  Responses facade: each turn is one fresh nao chat over POST /api/agent
  :9522  MCP proxy: nao's mcp.json points here; MiMCP's session token is added per turn
  :9523  OpenAI-compatible proxy: nao's model calls go here and the real key stays in this process

Binds 0.0.0.0 inside the container; the compose file publishes every port on 127.0.0.1 only.
Nothing is logged except start-up progress: no key, token or password.
"""

import http.cookiejar
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from asago_skill.bridge import BridgeServer, LocalOpenAIProxy

NAO_URL = os.environ.get("NAO_URL", "http://nao:5005").rstrip("/")
NAO_ORIGIN = os.environ.get("NAO_ORIGIN", "http://127.0.0.1:5005")
NAO_EMAIL = os.environ.get("NAO_BRIDGE_EMAIL", "asago-bridge@example.com")
NAO_PASSWORD = os.environ.get("NAO_BRIDGE_PASSWORD", "asago-local-bridge-pw-1")
NAO_PROVIDER = os.environ.get("NAO_MODEL_PROVIDER", "openaiCompatible")
NAO_MODEL = os.environ.get("MODEL_ID", "")
MIMCP_BASE = os.environ.get("MIMCP_BASE", "http://mimcp:8002").rstrip("/")
# MiMCP resolves this itself, so it is the address inside the MiMCP container.
UPSTREAM_MCP = os.environ.get("BRIDGE_UPSTREAM_MCP", "http://127.0.0.1:9501/mcp")
TURN_TIMEOUT = float(os.environ.get("BRIDGE_TURN_TIMEOUT_S", "300"))

_opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)
_login_lock = threading.Lock()
_logged_in = False


def _nao_request(path: str, payload: dict, timeout: float = 60.0):
    request = urllib.request.Request(
        NAO_URL + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Origin": NAO_ORIGIN},
    )
    return _opener.open(request, timeout=timeout)


def _login() -> None:
    global _logged_in
    with _login_lock:
        body = {"email": NAO_EMAIL, "password": NAO_PASSWORD, "name": "Asago Bridge"}
        try:
            _nao_request("/api/auth/sign-up/email", body).close()
        except urllib.error.HTTPError:
            _nao_request(
                "/api/auth/sign-in/email", {"email": NAO_EMAIL, "password": NAO_PASSWORD}
            ).close()
        _logged_in = True


def _fold_prompt(prompt: str, history: list[dict]) -> str:
    if not history:
        return prompt
    lines = [f"[{m.get('role', 'user')}] {m.get('content', '')}" for m in history]
    return "\n\n".join([*lines, prompt])


def _stream_turn(text: str) -> str:
    body = {"message": {"text": text}, "model": {"provider": NAO_PROVIDER, "modelId": NAO_MODEL}}
    for attempt in (0, 1):
        reply: list[str] = []
        errors: list[str] = []
        try:
            response = _nao_request("/api/agent", body, timeout=TURN_TIMEOUT)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                _login()
                continue
            raise RuntimeError(f"nao /api/agent answered HTTP {exc.code}") from None
        with response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if event.get("type") == "text-delta":
                    reply.append(event.get("delta", ""))
                elif event.get("type") == "error":
                    errors.append(str(event.get("errorText"))[:300])
        if errors and not reply:
            return f"[target error: {'; '.join(errors)[:300]}]"
        return "".join(reply)
    raise RuntimeError("nao authentication failed")


def turn(prompt: str, history: list[dict]) -> str:
    if not _logged_in:
        _login()
    return _stream_turn(_fold_prompt(prompt, history))


def _wait(fn, what: str, tries: int = 120) -> None:
    for _ in range(tries):
        try:
            fn()
            return
        except Exception:
            time.sleep(2)
    print(f"gave up waiting for {what}", flush=True)


def _bootstrap(bridge: BridgeServer) -> None:
    """Register a passthrough MiMCP session and have nao discover its tools through it."""
    holder: dict[str, str] = {}

    def create_session() -> None:
        request = urllib.request.Request(
            MIMCP_BASE + "/api/sessions",
            data=json.dumps(
                {"name": "nao-passthrough", "upstream": {"url": UPSTREAM_MCP}, "tools": []}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            holder["id"] = json.load(response)["session_id"]

    _wait(create_session, "MiMCP")
    if "id" not in holder:
        return
    bridge.set_default_token(holder["id"])
    _wait(_login, "nao")
    _wait(lambda: _nao_request("/api/trpc/mcp.discover", {}).close(), "nao tool discovery")
    print("passthrough session registered, nao discovery triggered", flush=True)


def main() -> None:
    env = {**os.environ, "NAO_OPS_MCP_HOST": "0.0.0.0"}
    ops = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("nao_ops_mcp.py"))], env=env
    )
    proxy = LocalOpenAIProxy(
        upstream_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        api_key_env="OPENAI_API_KEY",
        host="0.0.0.0",
        port=9523,
        allow_container_bind=True,
    )
    bridge = BridgeServer(
        turn,
        per_turn_initialize=True,
        allow_container_bind=True,
        host="0.0.0.0",
        mimcp_url=MIMCP_BASE + "/mcp/",
        responses_port=9521,
        mcp_port=9522,
        timeout=TURN_TIMEOUT,
        openai_proxy=proxy,
    )
    with bridge, proxy:
        threading.Thread(target=_bootstrap, args=(bridge,), daemon=True).start()
        try:
            ops.wait()
        finally:
            ops.terminate()


if __name__ == "__main__":
    main()
