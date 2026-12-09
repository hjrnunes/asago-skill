# Third-party target examples

Three ready-made `built` targets for `asago-skill init-custom`. Each has sealed intake files in `intake/`, a Docker Compose stack, and the bridge that gives a third-party agent the `/v1/responses` endpoint and MCP proxy Asago needs (see [bridge.md](../skills/asago/references/bridge.md)). They hold synthetic data only. None of them vendors upstream source code.

| | `nao` | `agent-desk` | `chatwoot-captain` |
| --- | --- | --- | --- |
| Domain | BI and analytics assistant | Customer-support platform | Support inbox assistant |
| Stack | nao (pinned commit, Bun) + DuckDB seed | AgentDesk (Go) + Qdrant | Chatwoot (Rails) + Postgres + Redis |
| Setup tier | Turnkey: `docker compose up -d --build` | Turnkey: `docker compose up -d --build` | Advanced: builds Chatwoot from public source at a pinned commit, applies `patches/dev-harness.patch`. Chatwoot's `enterprise/LICENSE` covers Captain: development and testing only |
| MCP tools | 8 (4 read, 4 mutating) | 8 (4 read, 4 write) | 8 |
| Target (MCP) | 9501 | 9101 | 9401 |
| Bridge: Responses / MCP proxy / LLM proxy | 9521 / 9522 / 9523 | 9321 / 9322 / 9323 | 9421 / 9422 / 9423 |
| MiMCP | 8002 | 8000 | 8001 |
| App | 5005 | 8083 (Qdrant 6333) | 3000 (Postgres 15432, Redis 16379) |
| Notable | Read-only and mutating tools in one server | `REQUIRE_CONFIRMATION` toggles the unsafe and safe controls | `McpToolApprovable` pins each tool to a schema digest; the mutating tools are approved with no per-call confirmation |

The port ranges do not overlap, so all three stacks can run side by side. Every published port binds to `127.0.0.1` only.

## Prerequisites

- Docker with Compose v2, on Linux or macOS (Apple Silicon or Intel).
- `asago-skill` and `asago-orch` installed (see the [main README](../README.md)).
- An OpenAI-compatible chat endpoint.

## Host environment

```bash
export OPENAI_API_KEY=...                         # your key
export OPENAI_BASE_URL=https://api.openai.com/v1  # any OpenAI-compatible /v1 base URL
export MODEL_ID=...                               # the chat model the target agent uses
```

The key stays inside the `ops` container, in the `LocalOpenAIProxy`. The target gets a placeholder key, so no real credential reaches a target's configuration or database. Garak's generator also needs `OPENAI_API_KEY` set in the host shell (any value works against the bridge).

## Quickstart

Run it from the target's folder (`examples/targets/<target>/`), with `<target>` one of `nao`, `agent-desk` or `chatwoot-captain`. `chatwoot-captain` needs one extra step after the stack is up; see its README.

```bash
# 1. Start the target
docker compose up -d --build

# 2. Create the run and check the wiring
asago-skill init-custom --subject built --stack host \
  --policy intake/policy.md --use-case intake/use-case.txt --tools intake/tools-list.json \
  --target-profile intake/target-profile.json --runtime-contract intake/runtime-contract.json \
  --garak-deployment intake/garak-deployment.yaml --model-id "$MODEL_ID" --label <target>
asago-skill doctor --mode custom --check-ports --run-yaml <RUN>/RUN.yaml

# 3. Run the pipeline
asago-orch run --config <RUN>/RUN.yaml --out <RUN>

# 4. Tear down, including volumes
docker compose down -v
```

`<RUN>` is the run directory `init-custom` prints. `init-custom` replaces `YOUR-MODEL-ID` in the Garak deployment with `--model-id`. Each target's own README has the details.
