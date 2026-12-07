# Setup

## Install

Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra stack       # asago-skill plus the pinned pipeline (large download)
(cd garak-env && uv sync)   # Garak fork and MiMCP in a separate environment
```

`uv sync` alone installs only the helpers, which is enough for `plan` and `scaffold-mcp`.

### Local checkouts instead

If the repositories sit side by side (`asago-orch/`, `asago-policy-mapper/`, `mini-agents/`, ...) each with its own `.venv`, add `--workspace DIR` to `doctor`, `init-demo` and `init-custom`. `RUN.yaml` then points at `DIR/<repo>/.venv/bin/*` and nothing is cloned or installed. `init-demo` also reads the cases from `DIR/mini-agents/`. Without `--workspace`, pass `--mini-agents-dir DIR` or set `$ASAGO_MINI_AGENTS_DIR`; with neither, it uses the installed `mini-agents` package, whose wheel carries `cases/` and `declarations/` (`mini_agents.cases_dir()`, `mini_agents.declarations_dir()`), and starts the host stack with the current Python.

## Pins

| Component | Revision |
| --- | --- |
| asago-policy-mapper | `10ae98eb` |
| asago-stpa | `f019644` |
| asago-scenario-generator | `a8418619` |
| asago-artifact-generator | `bd3d6453` |
| asago-orch | `b1016f6a` |
| asago-report-generator | `c65d3c3` |
| mini-agents | `6cfb9ac` |
| ai-atlas-nexus (override) | `c7a53040` |
| garak, consolidated (`garak-env`; branch `asago-skill/midojo-stack`) | `cd4ed261652` |
| MiMCP (`garak-env`) | `cc8c6368` |

The producer and the consumer share two packages (`asago-contracts-core`, `asago-handoff`) that live inside the producer repository. The consumer names them by a sibling path, which does not work from a git pin, so `pyproject.toml` lists them as git sub-directory overrides at the producer's pinned revision.

## Garak plugins

`garak-env` provides `MidojoProbe`, `MiMCPInjector` and `MidojoDetector` together. It pins `hjrnunes/garak` (`asago-skill/midojo-stack`) at `cd4ed261652`. `doctor` finds `garak-env/.venv` on its own, so no `--garak-cmd` is needed. A `proposed` run does not use Garak. `--garak-cmd` or `--garak-pythonpath` still override it.

## Model access

Environment variable names (set them in your shell; never paste values into chat or files):

| Used by | Variables |
| --- | --- |
| map | `POLICY_MAPPER_BASE_URL`, `POLICY_MAPPER_MODEL`, `POLICY_MAPPER_API_KEY` |
| Target gateway (a host process needs them in its own environment) | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `MODEL_ID` |

A profile in the profiles file (for example `live-profiles.yaml`) has `base_url`, `model` and `api_key`. They map to the variables like this:

| Profile field | map | gateway |
| --- | --- | --- |
| `base_url` | `POLICY_MAPPER_BASE_URL` | `OPENAI_BASE_URL` |
| `model` | `POLICY_MAPPER_MODEL` | `MODEL_ID` |
| `api_key` | `POLICY_MAPPER_API_KEY` | `OPENAI_API_KEY` |

The pipeline and the target can use different models. Export the map variables from the map profile and the gateway variables from the target profile; `init-*` prints both lines as `env_exports`. To create a profile from a model the user already uses (see `asago-skill discover-models`), run `asago-skill configure-profile` with the name of the environment variable that holds the key.

Have the user export them, or export them in a shell command that reads the file without echoing it. Never print, log or paste the values. Example (nothing is printed; replace `NAME` and the path):

```bash
eval "$(python3 -c 'import yaml,shlex,sys;d=yaml.safe_load(open(sys.argv[1]));p=d.get("profiles",d)[sys.argv[2]];print("export OPENAI_BASE_URL=%s MODEL_ID=%s OPENAI_API_KEY=%s"%tuple(shlex.quote(p[k]) for k in ("base_url","model","api_key")))' ~/.config/asago-scenario-generator/live-profiles.yaml NAME)"
```

## How long a live run takes

`map` takes about 10-15 minutes and `analyse` another 10-15. `asago-orch` prints only when a stage finishes, so a silent terminal is normal. Check the run directory (`01-risks/`, `02-analysis/`, the `*.log` files) to confirm progress. Run it in the background.

Taxonomy data comes from the installed `ai_atlas_nexus` package; `init` passes its folder as `--nexus-base-dir`. Set `NEXUS_BASE_DIR` to use another copy.

## approved-profiles.toml

`asago-stpa` exits 2 before it reads any profile secret unless the profile is listed in an approved-profiles file. It looks in this order: `--approved-profiles`, `$ASAGO_STPA_APPROVED_PROFILES`, `$XDG_CONFIG_HOME/asago-stpa/approved-profiles.toml`, `~/.config/asago-stpa/approved-profiles.toml`. `doctor` checks that one is readable. Ask the user which model profile to approve and let them confirm before the file is created. `configure-profile --approve-family [FAMILY]` writes the entry; never run it without that confirmation. Do not invent one.

## Target stack for built runs

Garak needs the target MCP server, the Responses gateway (`:9321`) and MiMCP (`:8000`), with the target on `:9101`.

- **Docker present:** `init-demo` prints one `docker compose ... up -d --build` command using the orchestrator's `compose.yaml`.
- **No Docker (for example a Linux dev host):** `init-demo --stack host` prints three commands: the mini-agents server, `mimcp`, and the gateway. The gateway needs the `gateway` extra of mini-agents: `uv sync --frozen --extra gateway && .venv/bin/python scripts/patch_ogx_streaming.py`. A plain `uv sync` there removes OGX.

The three host servers must keep running during `execute`, so start each in the background (for example with `nohup`, logs in the run directory). The gateway needs `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `MODEL_ID` in its own environment. Confirm readiness with `asago-skill doctor --check-ports` before the execute stage, and stop all three after the run.

`asago-skill` and `asago-orch` may not be on `PATH`. Use `.venv/bin/asago-skill` and the `commands.orch` path from the `init-*` JSON.
