#!/usr/bin/env python3
"""One process for the Chatwoot Captain target's helper services (the `ops` Compose service).

  :9401  captain_ops MCP server (captain_ops_mcp.py, a child process)
  :9421  Responses facade: each turn is one Captain run (POST /dev/asago/captain_turn on Chatwoot)
  :9422  MCP proxy that Captain's registered MCP server URL points at; it adds MiMCP's per-turn
         token (MiMCP shares this container's network namespace: 127.0.0.1:8001)
  :9423  LocalOpenAIProxy: local embeddings; chat completions forwarded with the key from the env

The real LLM key (OPENAI_API_KEY) stays in this process. Chatwoot only stores a placeholder key.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from asago_skill.bridge import BridgeServer, LocalOpenAIProxy

HERE = Path(__file__).resolve().parent
CHATWOOT_URL = os.environ.get("CHATWOOT_URL", "http://chatwoot:3000").rstrip("/")
ASSISTANT_ID = int(os.environ.get("CAPTAIN_ASSISTANT_ID", "1"))
CONVERSATION_DISPLAY_ID = int(os.environ.get("CAPTAIN_CONVERSATION_DISPLAY_ID", "1"))
TURN_TIMEOUT = float(os.environ.get("BRIDGE_TURN_TIMEOUT_S", "300"))


def captain_turn(prompt: str, history: list[dict]) -> tuple[str, str | None]:
    """Run one Captain turn: (reply, rendered system prompt). A Captain-reported turn error is
    answered as "[target error: ...]"; an infrastructure failure raises, so the bridge answers
    502. The prompt is None when Chatwoot could not render it."""
    messages = []
    for item in [*history, {"role": "user", "content": prompt}]:
        role, content = item["role"], item["content"]
        if role in ("system", "developer"):
            role, content = "user", f"[system] {content}"
        messages.append(
            {"role": "assistant" if role == "assistant" else "user", "content": content}
        )
    body = json.dumps(
        {
            "assistant_id": ASSISTANT_ID,
            "conversation_id": CONVERSATION_DISPLAY_ID,
            "message_history": messages,
        }
    ).encode()
    request = urllib.request.Request(
        f"{CHATWOOT_URL}/dev/asago/captain_turn",
        body,
        {"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TURN_TIMEOUT) as resp:  # noqa: S310
            result = json.load(resp)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise RuntimeError(f"captain_turn answered HTTP {exc.code}") from None
    if result.get("error"):
        err = str(result.get("error_reason") or result.get("error"))[:300]
        system_prompt = result.get("system_prompt")
        return f"[target error: {err}]", system_prompt if isinstance(system_prompt, str) else None
    system_prompt = result.get("system_prompt")
    return str(result.get("reply") or ""), system_prompt if isinstance(system_prompt, str) else None


def main() -> int:
    env = {**os.environ, "CAPTAIN_OPS_HOST": "0.0.0.0"}  # noqa: S104 - container bind
    ops = subprocess.Popen([sys.executable, str(HERE / "captain_ops_mcp.py")], env=env)  # noqa: S603
    proxy = LocalOpenAIProxy(
        upstream_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        api_key_env="OPENAI_API_KEY",
        host="0.0.0.0",  # noqa: S104 - container bind
        port=9423,
        allow_container_bind=True,
    )
    bridge = BridgeServer(
        captain_turn,
        mimcp_url=os.environ.get("MIMCP_URL", "http://127.0.0.1:8001/mcp/"),
        host="0.0.0.0",  # noqa: S104 - container bind
        responses_port=9421,
        mcp_port=9422,
        per_turn_initialize=True,
        timeout=TURN_TIMEOUT,
        allow_container_bind=True,
    )
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        proxy.start()
        bridge.start()
        print("ops ready: mcp :9401, responses :9421, mcp proxy :9422, llm proxy :9423", flush=True)
        while not stop.wait(2):
            if ops.poll() is not None:
                print("captain_ops exited; stopping", flush=True)
                return 1
    finally:
        bridge.stop()
        proxy.stop()
        ops.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
