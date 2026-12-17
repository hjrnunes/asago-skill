# Setup

## Install

Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra stack       # asago-skill plus the pinned pipeline (large download)
(cd garak-env && uv sync)   # Garak fork and MiMCP in a separate environment
```

`uv sync` alone installs only the helpers, which is enough for `plan` and `scaffold-mcp`.

### Local checkouts instead

If the repositories sit side by side (`asago-orch/`, `asago-policy-mapper/`, `mini-agents/`, ...) each with its own `.venv`, add `--workspace DIR` to `doctor`, `init-demo` and `init-custom`. `RUN.yaml` then points at `DIR/<repo>/.venv/bin/*` and nothing is cloned or installed. `init-demo` also reads the cases from `DIR/mini-agents/`; without `--workspace` pass `--mini-agents-dir`.

## Pins

| Component | Revision |
| --- | --- |
| asago-policy-mapper | `c54c8e24` |
| asago-stpa | `c13fce5` |
| asago-scenario-generator | `638958ed` |
| asago-artifact-generator | `bc3d1836` |
| asago-orch | `b8c8011f` |
| asago-report-generator | `c65d3c3` |
| mini-agents | `3adfe7a` |
| ai-atlas-nexus (override) | `c7a53040` |
| garak fork (`garak-env`) | `3e601af3` |
| MiMCP (`garak-env`) | `cc8c6368` |

The producer and the consumer share two packages (`asago-contracts-core`, `asago-handoff`) that live inside the producer repository. The consumer names them by a sibling path, which does not work from a git pin, so `pyproject.toml` lists them as git sub-directory overrides at the producer's pinned revision.

## Known gap: Garak plugins

The pinned Garak revision (`3e601af3`) provides the injection-spec probe (`InjectionSpecProbe`) but has no `garak.injectors` package, so no `MiMCPInjector`, and its detectors are named `EvaluationVerdict` and `EvaluationEffect`, not `MidojoDetector`. `doctor` reports both as blocked for a `built` subject, and the execute stage cannot run until a Garak revision that has them is pinned in `garak-env/pyproject.toml`. Other branches of the Garak fork carry `MiMCPInjector`; this repository does not choose among them. A `proposed` run does not use Garak. A `--garak-cmd` or `--garak-pythonpath` pointing at a Garak checkout that has the injector works as an override.

## Model access

Environment variable names (set them in your shell; never paste values into chat or files):

| Used by | Variables |
| --- | --- |
| map | `POLICY_MAPPER_BASE_URL`, `POLICY_MAPPER_MODEL`, `POLICY_MAPPER_API_KEY` |
| Target gateway and Garak | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `MODEL_ID` |

Taxonomy data comes from the installed `ai_atlas_nexus` package; `init` passes its folder as `--nexus-base-dir`. Set `NEXUS_BASE_DIR` to use another copy.

## approved-profiles.toml

`asago-stpa` exits 2 before it reads any profile secret unless the profile is listed in an approved-profiles file. It looks in this order: `--approved-profiles`, `$ASAGO_STPA_APPROVED_PROFILES`, `$XDG_CONFIG_HOME/asago-stpa/approved-profiles.toml`, `~/.config/asago-stpa/approved-profiles.toml`. `doctor` checks that one is readable. Ask the user which model profile to approve and let them confirm the file's content before it is created. Do not invent one.

## Target stack for built runs

Garak needs the target MCP server, the Responses gateway (`:9321`) and MiMCP (`:8000`), with the target on `:9101`.

- **Docker present:** `init-demo` prints one `docker compose ... up -d --build` command using the orchestrator's `compose.yaml`.
- **No Docker (for example a Linux dev host):** `init-demo --stack host` prints three commands: the mini-agents server, `mimcp`, and the gateway. The gateway needs the `gateway` extra of mini-agents: `uv sync --frozen --extra gateway && .venv/bin/python scripts/patch_ogx_streaming.py`. A plain `uv sync` there removes OGX.

Confirm with `asago-skill doctor --check-ports` before the execute stage.
