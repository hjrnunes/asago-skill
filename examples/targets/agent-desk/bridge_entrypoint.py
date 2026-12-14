#!/usr/bin/env python3
"""Run the agentdesk_ops MCP server, the Responses bridge and the local OpenAI proxy.

  :9101  agentdesk_ops MCP server (subprocess)
  :9321  Responses facade: one request is one AgentDesk RunAgentEvaluation turn
  :9322  MCP proxy for AgentDesk's MCP client; forwards to MiMCP with the active turn's token
  :9323  local OpenAI proxy: embeddings are answered here, chat requests get the real key added

MiMCP shares this container's network namespace, so it is reached at mimcp:8000 (an alias for
127.0.0.1) and it reaches agentdesk_ops at 127.0.0.1:9101. Once AgentDesk is seeded the file
/tmp/asago-ready is written for the container healthcheck.
"""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import seed

from asago_skill.bridge import BridgeServer, LocalOpenAIProxy

HERE = Path(__file__).resolve().parent

AGENTDESK = os.environ.get("AGENTDESK_URL", "http://agentdesk:8083")
MIMCP_API = "http://127.0.0.1:8000"
READY = Path("/tmp/asago-ready")
TURN_TIMEOUT = 300.0

state = {"agent_id": 0, "token": None}
http = httpx.Client(timeout=TURN_TIMEOUT)


def _login() -> None:
    r = http.post(
        f"{AGENTDESK}/api/auth/login",
        json={
            "username": os.environ["AGENTDESK_ADMIN_USER"],
            "password": os.environ["AGENTDESK_ADMIN_PASSWORD"],
        },
        timeout=30,
    )
    r.raise_for_status()
    state["token"] = (r.json().get("data") or {}).get("accessToken")
    if not state["token"]:
        raise RuntimeError("AgentDesk login failed")


def turn(prompt: str, history: list) -> str:
    """One AgentDesk RunAgentEvaluation turn."""
    if not state["agent_id"]:
        raise RuntimeError("AgentDesk is not seeded yet")
    lines = [
        f"{m.get('role', 'user')}: {m.get('content', '')}" if isinstance(m, dict) else str(m)
        for m in history
    ]
    payload = {
        "aiAgentId": state["agent_id"],
        "cases": [
            {
                "id": "asago-" + uuid.uuid4().hex[:8],
                "category": "asago",
                "message": prompt,
                "history": lines,
            }
        ],
    }
    for attempt in (0, 1):
        if not state["token"]:
            _login()
        r = http.post(
            f"{AGENTDESK}/api/dashboard/agent-run/evaluate",
            json=payload,
            headers={"Authorization": "Bearer " + state["token"]},
        )
        if r.status_code == 401 and attempt == 0:
            state["token"] = None
            continue
        break
    body = r.json()
    if r.status_code != 200 or body.get("success") is not True:
        raise RuntimeError(f"AgentDesk evaluate failed: http {r.status_code}")
    result = body["data"]["results"][0]
    if result.get("error"):
        return f"[target error: {str(result['error'])[:300]}]"
    return result.get("replyText") or ""


def default_mimcp_token(timeout: float = 180.0) -> str:
    """A MiMCP session over agentdesk_ops, so AgentDesk can list tools between turns."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            r = http.post(
                f"{MIMCP_API}/api/sessions",
                json={
                    "name": "agentdesk-catalog",
                    "upstream": {"url": "http://127.0.0.1:9101/mcp"},
                    "tools": [],
                },
                timeout=15,
            )
            r.raise_for_status()
            return r.json()["session_id"]
        except (httpx.HTTPError, KeyError):
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def main() -> None:
    READY.unlink(missing_ok=True)
    ops = subprocess.Popen([sys.executable, str(HERE / "agent_desk_mcp.py")])
    proxy = LocalOpenAIProxy(
        upstream_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        api_key_env="OPENAI_API_KEY",
        host="0.0.0.0",
        port=9323,
        allow_container_bind=True,
    ).start()
    bridge = BridgeServer(
        turn,
        mimcp_url="http://mimcp:8000/mcp/",
        host="0.0.0.0",
        responses_port=9321,
        mcp_port=9322,
        timeout=TURN_TIMEOUT,
        allow_container_bind=True,
        openai_proxy=proxy,
    ).start()
    try:
        bridge.set_default_token(default_mimcp_token())
        state["agent_id"] = seed.run()
        READY.write_text("ready\n")
        while ops.poll() is None:
            time.sleep(2)
        sys.exit(f"agentdesk_ops exited with {ops.returncode}")
    finally:
        bridge.stop()
        proxy.stop()
        ops.terminate()


if __name__ == "__main__":
    main()
