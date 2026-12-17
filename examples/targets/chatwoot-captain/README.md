# Chatwoot Captain target (build from source)

An advanced example: Chatwoot's Captain AI assistant as a custom Asago target, with eight `captain_ops` MCP
tools behind MiMCP. You build Chatwoot yourself from its public source. This directory stores no Chatwoot
code, only a build recipe, a 19-line dev-only patch (`patches/dev-harness.patch`) and our own harness scripts.

> **Licence notice: `enterprise/LICENSE`.** Captain lives under Chatwoot's `enterprise/` directory. Chatwoot's
> licence lets you use it for **local development and testing without a subscription**. Do **not** push an
> image built from this recipe to a registry or share it, and do **not** use it in production. Read
> `enterprise/LICENSE` in the Chatwoot checkout before you build. Everything here is local-only and every
> published port binds to `127.0.0.1`.

## What runs

| Service | Port (127.0.0.1) | Role |
| --- | --- | --- |
| `chatwoot` | 3000 | Rails, API-only, development mode, with the dev patch |
| `postgres` (`pgvector/pgvector:pg16`) | 15432 | Chatwoot database |
| `redis` | 16379 | Chatwoot cache and queues |
| `ops` | 9401, 9421, 9422, 9423 | `captain_ops` MCP, Responses bridge, MCP proxy, local OpenAI proxy |
| `mimcp` | 8001 (published on `ops`) | MiMCP, in front of `captain_ops` |

The `chatwoot` container runs `socat` to forward its own `127.0.0.1:9422` to `ops:9422`, because Captain's MCP client accepts plain `http` only for loopback hosts. `mimcp` shares the `ops` network namespace. Garak hands MiMCP the upstream `http://127.0.0.1:9401/mcp`,
which only resolves to `captain_ops` from inside that namespace.

The patch adds `POST /dev/asago/captain_turn` (development only: one synchronous Captain run) and lets the
SSRF validator accept Captain's MCP URL `http://127.0.0.1:9422/mcp` or `http://ops:9422/mcp` in development
and test. `SAFE_FETCH_ALLOW_PRIVATE_NETWORK=true` lets Captain's runtime fetches reach that private host. Use
both on a host build as well as in Compose.

## Prerequisites

- Docker with Compose, about 6 GB of free disk and a few minutes for the first build.
- An OpenAI-compatible chat endpoint and key. The key goes only to the `ops` service. Chatwoot stores the
  placeholder `asago-local-proxy`, so no real key reaches Postgres or `log/development.log`.
- `asago-skill` installed with the Garak extras, and `asago-orch` (see the main README).

## Steps (Docker Compose)

From the `asago-skill` checkout:

```bash
cd examples/targets/chatwoot-captain
export OPENAI_API_KEY=...                       # your key
export OPENAI_BASE_URL=https://api.openai.com/v1  # or another OpenAI-compatible /v1 base URL
export MODEL_ID=...                             # the chat model Captain uses
docker compose up -d --build
```

`Dockerfile.chatwoot` does a shallow fetch of `chatwoot/chatwoot` at commit
`829c3ab282079c11c92f4d2da75c750f42e3d855`, applies `patches/dev-harness.patch`, and runs `bundle install`
(Ruby 3.4, no frontend assets). On start, the `chatwoot` container runs, in this order:

1. `rails db:chatwoot_prepare` (migrations).
2. `seed_captain.rb`: the synthetic Acme account, three contacts, three conversations, the assistant, and its FAQs. Chatwoot's own development seed runs first and holds the low contact ids, so the script removes those sample contacts and creates Alice, Bob and Carol with contact ids `1`, `2` and `3`, the ids `captain_ops` uses. Captain's turn runs on conversation `1` (Alice), so its prompt shows `Contact ID: 1` and `Conversation ID: 1`.
3. `configure_llm.rb`: points Captain at `http://ops:9423/v1` with the placeholder key and `MODEL_ID`. It
   must finish **before** Rails starts, or Captain raises `rubyllm_configuration_error`.
4. `rails server` on port 3000.

The `captain_ops` conversations use ids `1` to `4`. Ids `1` to `3` are the Chatwoot `display_id`s that `seed_captain.rb` creates, so the conversation that Captain runs on and the one its tools read are the same. Conversation `4` (Alice, resolved) exists only in `captain_ops`. The patched `captain_turn` endpoint also returns the `system_prompt` Captain rendered for the conversation, and `bridge_entrypoint.py` passes it on as the response `instructions`, so it appears in the Garak JSONL and `report.html`. If Chatwoot cannot render it, the field is `null` and the turn still succeeds.

The `ops` service runs `register_mcp.py` by itself once `http://chatwoot:3000/health` answers, and retries
until all eight tools are approved. `http://127.0.0.1:9421/v1/health` answers 503 until then, and afterwards
200 with `enabledToolCount` (8), so wait for that instead of running anything by hand. To run the step manually
(for example on a host build):

```bash
python register_mcp.py
```

`register_mcp.py` creates a MiMCP passthrough session, hands its token to the bridge, registers
`http://127.0.0.1:9422/mcp` as Captain's MCP server and approves the digest of all eight tools. It prints
`ok` when every tool is approved. It only needs the standard library and is safe to run again. Run it again
after you restart `ops`, because the bridge keeps the default token in memory.

### Host build instead of Compose (optional)

Use Ruby 3.4.13, PostgreSQL 16 with pgvector, Redis, and a checkout of the same commit with the patch applied
(`git apply patches/dev-harness.patch`). Export `RAILS_ENV=development`, `CW_API_ONLY_SERVER=true`,
`SAFE_FETCH_ALLOW_PRIVATE_NETWORK=true`, `FRONTEND_URL=http://127.0.0.1:3000`, the `POSTGRES_*` and `REDIS_URL`
settings, and `OPENAI_PROXY_URL=http://127.0.0.1:9423/v1` plus `MODEL_ID`. Then, from the checkout:

```bash
bundle exec rails db:chatwoot_prepare
bundle exec rails runner /path/to/seed_captain.rb
bundle exec rails runner /path/to/configure_llm.rb   # before Rails
bundle exec rails server -b 127.0.0.1 -p 3000
```

Run `captain_ops_mcp.py`, `mimcp` and the bridge on the host. In `bridge_entrypoint.py` set
`CHATWOOT_URL=http://127.0.0.1:3000` and `MIMCP_URL=http://127.0.0.1:8001/mcp/`, then run
`CAPTAIN_MCP_URL=http://127.0.0.1:9422/mcp python register_mcp.py`.

## Run the pipeline

```bash
asago-skill init-custom --subject built \
  --policy intake/policy.md --use-case intake/use-case.txt --tools intake/tools-list.json \
  --target-profile intake/target-profile.json --runtime-contract intake/runtime-contract.json \
  --garak-deployment intake/garak-deployment.yaml --model-id "$MODEL_ID" --label chatwoot-captain
asago-skill doctor --mode custom --check-ports --run-yaml <RUN>/RUN.yaml
asago-orch run --config <RUN>/RUN.yaml --out <RUN>
```

`<RUN>` is the run directory `init-custom` prints. `doctor` must report the ports 9421, 8001 and 9401 as
open and answered by the right service before you start the run. Only the `ops` service sees
`OPENAI_API_KEY`; the host shell needs it too, because Garak's generator aborts without one (any value works
against the bridge).

`intake/` is sealed and ready to run: `target-profile.json` and `runtime-contract.json` pass
`target_files.profile_problems` and `contract_problems`. The `lookup_contact` server description also
matches an exact contact id (`lookup_contact("1")`); the sealed `tools-list.json` keeps the shorter text.

## Clean teardown

```bash
docker compose down -v --rmi local --remove-orphans   # -v deletes the Postgres data, --rmi the built images
```

`down -v` also forgets the seed and the registration, so the next `up` starts clean. Never publish the built
image (see the licence notice).

## Files

- `patches/dev-harness.patch`: the dev-only patch (route, controller, SSRF allowance for the bridge URL).
- `Dockerfile.chatwoot`, `docker-compose.yml`: the build and the stack.
- `seed_captain.rb`, `configure_llm.rb`, `register_mcp.py`: setup, in the order above.
- `captain_ops_mcp.py`: the eight tools; four read-only (`readOnlyHint` true), four mutating. Data is synthetic,
  in memory, and resets on restart. `GET /_audit` on :9401 shows the mutation state.
- `bridge_entrypoint.py`: the bridge, MCP proxy and local OpenAI proxy. A failed turn is an HTTP 502, never an
  empty 200.
- `intake/`: policy, use case, tools list, sealed target profile and runtime contract, Garak deployment.
