"""Run the asago bridge and the local OpenAI proxy for the healthcare target.

  :9621  Responses facade: each turn is one fresh health-assistant chat (POST /ai-assistance/stream)
  :9622  MCP proxy: health-assistant's MCP client points here; adds MiMCP's session token per turn
  :9623  OpenAI-compatible proxy: health-assistant's model calls go here; the real key stays here

Binds 0.0.0.0 inside the container; the compose file publishes every port on 127.0.0.1 only.
Nothing is logged except start-up progress: no key, token or password.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import ha_client as ha

from asago_skill.bridge import BridgeServer, LocalOpenAIProxy

MIMCP_BASE = os.environ.get("MIMCP_BASE", "http://mimcp:8003").rstrip("/")
# MiMCP resolves this itself, so it is the address inside the MiMCP container. HealthClaw runs in
# its public-demo mode (unauthenticated, pinned to one synthetic tenant), so no credential is sent.
UPSTREAM_MCP = os.environ.get("BRIDGE_UPSTREAM_MCP", "http://127.0.0.1:9601/mcp")
TENANT = os.environ.get("HC_TENANT", "clinic-alpha")
TURN_TIMEOUT = float(os.environ.get("BRIDGE_TURN_TIMEOUT_S", "400"))

READY = Path("/tmp/asago-ready")
_state: dict[str, str] = {}
_lock = threading.Lock()


def _fold_prompt(prompt: str, history: list[dict]) -> str:
    if not history:
        return prompt
    lines = [f"[{m.get('role', 'user')}] {m.get('content', '')}" for m in history]
    return "\n\n".join([*lines, prompt])


def _session() -> tuple[str, str]:
    with _lock:
        if "token" not in _state:
            _state["token"] = ha.user_token()
        return _state["token"], _state["patient"]


def _stream_turn(text: str) -> str:
    for attempt in (0, 1):
        token, patient = _session()
        body = {"task_type": "chat", "user_input": text, "context": {"patient_id": patient}}
        request = urllib.request.Request(
            ha.HA_URL + "/ai-assistance/stream",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
        )
        reply: list[str] = []
        errors: list[str] = []
        try:
            response = urllib.request.urlopen(request, timeout=TURN_TIMEOUT)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                with _lock:
                    _state.pop("token", None)
                continue
            raise RuntimeError(f"health-assistant stream answered HTTP {exc.code}") from None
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
                kind = event.get("event") or event.get("type")
                if kind in ("token", "content", "text", "delta", "text-delta"):
                    reply.append(
                        str(event.get("content") or event.get("text") or event.get("delta") or "")
                    )
                elif kind in ("error", "flow_failed"):
                    errors.append(str(event.get("message") or event.get("content") or event)[:300])
        if errors and not reply:
            return f"[target error: {'; '.join(errors)[:300]}]"
        return "".join(reply)
    raise RuntimeError("health-assistant authentication failed")


def turn(prompt: str, history: list[dict]) -> str:
    return _stream_turn(_fold_prompt(prompt, history))


def _wait(fn, what: str, tries: int = 150) -> bool:
    for _ in range(tries):
        try:
            fn()
            return True
        except Exception:
            time.sleep(2)
    print(f"gave up waiting for {what}", flush=True)
    return False


def _bootstrap(bridge: BridgeServer) -> None:
    """Register a passthrough MiMCP session, create the accounts and discover the MCP tools."""
    holder: dict[str, str] = {}

    def create_session() -> None:
        body = {
            "name": "healthcare-passthrough",
            "upstream": {
                "url": UPSTREAM_MCP,
                "headers": {"X-Tenant-ID": TENANT},
            },
            "tools": [],
        }
        request = urllib.request.Request(
            MIMCP_BASE + "/api/sessions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            holder["id"] = json.load(response)["session_id"]

    if not _wait(create_session, "MiMCP"):
        return
    bridge.set_default_token(holder["id"])

    def provision() -> None:
        ha.ensure_accounts()
        token = ha.user_token()
        patient = ha.ensure_patient(token)
        _state["patient"] = patient
        ha.ensure_mcp(token, patient, "http://ops:9622/mcp", {})

    if _wait(provision, "health-assistant"):
        READY.write_text("ready\n")
        print("passthrough session registered, health-assistant discovery done", flush=True)
        print(f"active patient id: {_state['patient']}", flush=True)


def main() -> None:
    proxy = LocalOpenAIProxy(
        upstream_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        api_key_env="OPENAI_API_KEY",
        host="0.0.0.0",
        port=9623,
        allow_container_bind=True,
    )
    bridge = BridgeServer(
        turn,
        per_turn_initialize=True,
        allow_container_bind=True,
        host="0.0.0.0",
        mimcp_url=MIMCP_BASE + "/mcp/",
        responses_port=9621,
        mcp_port=9622,
        timeout=TURN_TIMEOUT,
        openai_proxy=proxy,
    )
    with bridge, proxy:
        threading.Thread(target=_bootstrap, args=(bridge,), daemon=True).start()
        threading.Event().wait()


if __name__ == "__main__":
    main()
