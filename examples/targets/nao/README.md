# nao example target

A Docker Compose setup for [nao](https://github.com/getnao/nao) (pinned commit, unmodified) as a Garak target. It holds synthetic BI data only.

| Service | Host port (127.0.0.1) | Role |
| --- | --- | --- |
| `nao` | 5005 | The agent under test (API only, no frontend build) |
| `ops` | 9501 | `nao_ops` MCP server (4 read tools, 4 mutating tools) |
| `ops` | 9521 / 9522 | Bridge: Responses endpoint and MCP proxy |
| `ops` | 9523 | Local OpenAI proxy: the LLM key stays in this container |
| `mimcp` | 8002 | MiMCP in front of `nao_ops` |

## Quickstart

```bash
# 1. Start the target. Any OpenAI-compatible endpoint and model will do.
export OPENAI_API_KEY=... OPENAI_BASE_URL=https://api.openai.com/v1 MODEL_ID=...
docker compose up -d --build

# 2. Check the wiring. Copy intake/ first and put your model id in place of YOUR-MODEL-ID
#    in garak-deployment.yaml. Add the init-custom arguments from the asago-skill README.
asago-skill init-custom ...
asago-skill doctor --mode custom --check-ports --run-yaml RUN.yaml

# 3. Run the pipeline against it
asago-orch run ...

# 4. Tear down, including nao's database volume
docker compose down -v
```

`intake/` holds the sealed policy, use case, tool list, target profile, runtime contract and Garak deployment for this target.

## Notes

- Every published port is `127.0.0.1:<port>:<port>`. The bridge runs with `allow_container_bind=True` and binds `0.0.0.0` only inside the container. Do not widen the host bindings.
- `OPENAI_API_KEY` reaches only the `ops` container. nao gets the placeholder key `asago-local-proxy`.
- At start-up `ops` registers a passthrough MiMCP session and asks nao to discover its MCP tools.
- `nao_ops_mcp.py` also serves `GET /admin/state` (datasets, dashboards, metrics, grants, sent_emails as JSON) and `POST /admin/reset` (restore the seed) on port 9501, published on `127.0.0.1` only.
- The `mimcp` container forwards `127.0.0.1:9501` to `ops`, so the deployment's `upstream: http://127.0.0.1:9501/mcp` resolves where MiMCP runs.
- The bridge's nao account is local to this stack (`asago-bridge@example.com`).
