# Bridge for third-party targets

Garak's `OpenAIResponsesGenerator` needs a `/v1/responses` endpoint, and MiMCP needs a per-turn session token on the target's MCP calls. Many agents give you neither. `asago_skill.bridge` (standard library only, so it works in the light install) supplies both on loopback.

```text
Garak -> BridgeServer :9321 /v1/responses -> your agent -> BridgeServer :9322 /mcp -> MiMCP :8000 -> upstream MCP
```

`BridgeServer` runs your `turn_fn(prompt, history) -> str` once per request. The request's `tools[0].authorization` is the MiMCP session token. For the length of the turn the MCP proxy adds `Authorization: Bearer <token>` to every call the agent sends to `:9322/mcp`, so the agent needs no token of its own. Point the agent's MCP client at `http://127.0.0.1:9322/mcp`.

```python
from asago_skill.bridge import BridgeServer


def send_turn(prompt: str, history: list[dict]) -> str:
    return my_agent.chat(history + [{"role": "user", "content": prompt}])  # your agent


with BridgeServer(send_turn, mimcp_url="http://127.0.0.1:8000/mcp/") as bridge:
    # Tool discovery and digest pinning happen outside a turn: give them a fallback token.
    # POST {"token": "..."} to http://127.0.0.1:9321/v1/admin/default_token, or:
    bridge.set_default_token(session_token)
    run_garak_here()  # point OpenAIResponsesGenerator.uri at http://127.0.0.1:9321/v1 (Garak appends /responses)
```

`history` holds the earlier messages as `{"role", "content"}` dicts (a system message first when the request has `instructions`). If `send_turn` raises, or returns a malformed result, the bridge answers HTTP `502` and clears the token. A failed turn is never an empty `200`. Turns run one at a time. `GET /v1/health` and `GET /v1/version` answer the way `doctor --check-ports` expects, so the port passes as the gateway. Ports: `responses_port` (default `9321`) and `mcp_port` (default `9322`); `0` picks a free one, readable as `bridge.responses_port` and `bridge.mcp_port`.

## Target-reported errors

When the target itself reports a turn, stream or max-steps error, return `"[target error: ...]"` as the reply (HTTP `200`). Do not raise. A raise becomes HTTP `502`, which the OpenAI SDK retries and Garak's `@backoff` loop retries again, so one bad turn stalls the run. Garak's `grade_output()` and `asago-report-generator` already classify this text as `inconclusive` / `target_error`. Keep `raise` for infrastructure failures: a failed login, an unseeded target, or an HTTP 5xx from the backend.

## Reporting the agent's system prompt

Garak records the `instructions` field of each `/v1/responses` answer, so the system prompt reaches the JSONL and `report.html`. Give the bridge the prompt in either of two ways:

- `BridgeServer(turn_fn, system_prompt="...")`: a fixed prompt, sent on every turn.
- Return `(reply, instructions)` from `turn_fn`, or `TurnResult(reply, instructions)` (or a dict with `"reply"` and `"instructions"`), for a prompt the agent renders per turn.

Pass `BridgeServer(..., openai_proxy=proxy)` (the `LocalOpenAIProxy` the agent calls) to capture, per turn, the first system or developer prompt the agent sends to the model and use it as `instructions` automatically; a turn `instructions` string still wins, and `system_prompt` is the last fallback.

A non-empty turn `instructions` string beats `system_prompt`. When it is `None`, empty or only whitespace, the bridge falls back to `system_prompt`. With neither, the answer carries no `instructions` field. A plain `str` return still works unchanged. `turn_fn` that returns anything else, such as a tuple of the wrong length or a non-string reply, gets a `502`.

## When to switch on the extras

- `per_turn_initialize=True`: the agent pools or reuses MCP connections, so it never sends `initialize` for the new session token. The bridge sends `initialize` and `notifications/initialized` to MiMCP with the turn's token before each turn. If MiMCP refuses, the turn is not run and the answer is `502`.
- `LocalOpenAIProxy`: the agent calls `/v1/embeddings`, or stores the LLM key in its own database. The agent talks to `http://127.0.0.1:9323/v1` with any placeholder key. The proxy serves deterministic unit-length hash embeddings (`dim` 1536 by default), and forwards `/v1/chat/completions` (JSON and SSE) and `/v1/models` to `upstream_base_url` with the key it reads in-process from `api_key_env` (default `OPENAI_API_KEY`) or from `api_key` (a string or a callable). With no key it answers `503`.

```python
from asago_skill.bridge import LocalOpenAIProxy

with LocalOpenAIProxy("https://llm.example/v1", api_key_env="OPENAI_API_KEY") as proxy:
    ...  # configure the agent with base URL http://127.0.0.1:9323/v1 and key "unused"
```

The hash embeddings only need to be stable and unit length, not good. They are enough to run an agent's retrieval over synthetic seed data, and they make no outside call.

## Security invariants

- Both servers bind to `127.0.0.1` only. Any other host raises `ValueError`, and so does a `mimcp_url` that is not loopback.
- `allow_container_bind=True` (keyword-only, off by default) is for a bridge that runs in a Docker container next to its agent and MiMCP. It also allows `host="0.0.0.0"`, and lets `mimcp_url` name a single-label Compose service such as `http://mimcp:8002/mcp/`. Other hosts, FQDNs and non-loopback IP literals still raise `ValueError`. Pair it with host port bindings of the form `127.0.0.1:<port>:<port>` in Docker Compose, never `<port>:<port>` or `0.0.0.0:<port>`, so the container's ports stay loopback-only on the host.
- Use synthetic seed data only. Never point the bridge at an agent that holds real customer records.
- Nothing is logged: no request line, header, token, key or upstream URL. Errors name the exception type, never its message.
- The real LLM key stays in the proxy's process. Do not write it into the agent's configuration, database or the run directory.
- The tokens are per run and live in memory only.

Check the wiring with `asago-skill doctor --check-ports --run-yaml RUN.yaml`, then run the `execute` stage.
