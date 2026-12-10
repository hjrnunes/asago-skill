# Setup

## Install

Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

Three tiers. `asago-skill setup` runs them for you (`--dry-run` prints the steps; re-running is safe):

```bash
uv sync --extra stack       # tier 1: asago-skill plus the pinned pipeline (large download)
(cd garak-env && uv sync)   # tier 2: Garak fork and MiMCP in a separate environment
asago-skill setup --tier host   # tier 3 (no Docker): the mini-agents gateway checkout
```

On a fresh checkout the first `uv run asago-skill ...` creates `.venv` silently before printing. Tell the user to expect the pause, or run `uv sync` first.

`uv sync` alone installs only the helpers, which is enough for `plan` and `scaffold-mcp`. `asago-skill setup --full` runs tiers 1 to 3; `--tier light|stack|garak|host` picks one.

Tier 3 clones mini-agents to `~/.local/share/asago/mini-agents` (or `$ASAGO_MINI_AGENTS_DIR`), checks out the pinned revision, runs `uv sync --frozen --extra gateway` and `.venv/bin/python scripts/patch_ogx_streaming.py`. `init-demo` and `doctor` find that checkout without `--mini-agents-dir`. `doctor` also checks that the installed `openai` accepts the timeout the generator builds, so a dependency skew shows up before a run.

### Local checkouts instead

If the repositories sit side by side (`asago-orch/`, `asago-policy-mapper/`, `mini-agents/`, ...) each with its own `.venv`, add `--workspace DIR` to `doctor`, `init-demo` and `init-custom`. `RUN.yaml` then points at `DIR/<repo>/.venv/bin/*` and nothing is cloned or installed. `init-demo` also reads the cases from `DIR/mini-agents/`. A `--workspace` folder with none of those repositories in it (for example the skill checkout itself) is not a workspace: with the stack installed (`uv sync --extra stack`) the commands come from the current environment and `init-*` notes it; otherwise the command exits `3`. Without `--workspace`, pass `--mini-agents-dir DIR` or set `$ASAGO_MINI_AGENTS_DIR`; with neither, it uses the installed `mini-agents` package, whose wheel carries `cases/` and `declarations/` (`mini_agents.cases_dir()`, `mini_agents.declarations_dir()`), and starts the host stack with the current Python.

## Pins

| Component | Revision |
| --- | --- |
| asago-policy-mapper, with the `decision` extra (branch `asago-skill/policy-mapper-stack`) | `1452107b` |
| asago-stpa | `d7625bc4` |
| asago-scenario-generator | `0823007a` |
| asago-artifact-generator | `18998a37` |
| asago-orch | `8b9ba13c` |
| asago-report-generator | `19ec5fea` |
| mini-agents | `1a36fce` |
| ai-atlas-nexus (override) | `c7a53040` |
| garak, consolidated (`garak-env`; branch `asago-skill/midojo-stack`) | `6e5b65d1b2a` |
| MiMCP (`garak-env`; `hjrnunes/MiMCP`, branch `feat/list-item-patch`) | `3a7f7af9` |

The producer and the consumer share two packages (`asago-contracts-core`, `asago-handoff`) that live inside the producer repository. The consumer names them by a sibling path, which does not work from a git pin, so `pyproject.toml` lists them as git sub-directory overrides at the producer's pinned revision.

## Third-party targets

To run Garak against your own agent, see [bridge.md](bridge.md). `asago_skill.bridge` is standard library only, so it works in the light install (`uv sync`).

## Garak plugins

`garak-env` provides `MidojoProbe`, `MiMCPInjector` and `MidojoDetector` together. It pins `hjrnunes/garak` (`asago-skill/midojo-stack`) at `6e5b65d1b2a`. `doctor` finds `garak-env/.venv` on its own, so no `--garak-cmd` is needed. A `proposed` run does not use Garak. `--garak-cmd` or `--garak-pythonpath` still override it.

## Model access

Environment variable names (set them in your shell; never paste values into chat or files):

| Used by | Variables |
| --- | --- |
| map | `POLICY_MAPPER_BASE_URL`, `POLICY_MAPPER_MODEL`, `POLICY_MAPPER_API_KEY` |
| Target gateway (a host process needs them in its own environment) | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `MODEL_ID` |

A profile in the profiles file (for example `live-profiles.yaml`) has `base_url`, `model` and `api_key`. Profiles are **top-level YAML keys**: `asago-stpa` and `asago-scenario-generator` do not read a `profiles:` wrapper, so `doctor` blocks on one and `configure-profile` refuses to write into one (delete the `profiles:` line and dedent). Also set `context_window` and `max_completion_tokens` on every pipeline profile: without them the artifact generator assumes a 32768 window and drops scenarios with `prompt_overflow` (`exported: 0`). They map to the variables like this:

| Profile field | map | gateway |
| --- | --- | --- |
| `base_url` | `POLICY_MAPPER_BASE_URL` | `OPENAI_BASE_URL` |
| `model` | `POLICY_MAPPER_MODEL` | `MODEL_ID` |
| `api_key` | `POLICY_MAPPER_API_KEY` | `OPENAI_API_KEY` |

The pipeline and the target can use different models. Export the map variables from the map profile and the gateway variables from the target profile; `init-*` prints both lines as `env_exports`. To create a profile from a model the user already uses (see `asago-skill discover-models`), run `asago-skill configure-profile` with the name of the environment variable that holds the key.

Have the user export them, or export them in a shell command that reads the file without echoing it. Never print, log or paste the values. `export-env` prints the `export` lines (it needs no system `python3` or PyYAML); run it through `eval` so nothing reaches the terminal. Use `.venv/bin/asago-skill` if it is not on `PATH`. Nothing is printed by this example (replace the path and `NAME`):

```bash
eval "$(asago-skill export-env --profiles-file ~/.config/asago/profiles.yaml --profile NAME --for target)"  # OPENAI_BASE_URL, OPENAI_API_KEY, MODEL_ID, OPENAICOMPATIBLE_API_KEY
eval "$(asago-skill export-env --profiles-file ~/.config/asago/profiles.yaml --profile NAME --for map)"     # POLICY_MAPPER_*, OPENAICOMPATIBLE_API_KEY
```

## Stage 1 retrieval models (embeddings and reranker)

Only Stage 1 (`map`, run by `asago-policy-mapper extract`) uses embeddings or a reranker. By default it downloads and runs two local `sentence-transformers` models from Hugging Face:

| Component | Local default | Override env var |
| --- | --- | --- |
| Embeddings (bi-encoder) | `all-mpnet-base-v2` | `POLICY_MAPPER_BI_ENCODER_MODEL` |
| Reranker (cross-encoder) | `cross-encoder/ms-marco-MiniLM-L-12-v2` | `POLICY_MAPPER_CROSS_ENCODER_MODEL` |

In the default query-generation mode, retrieval fuses `BM25Okapi` with bi-encoder embeddings via RRF and passes candidates to LLM grounding; the cross-encoder is loaded by default and scored on fallback chunks (or when `--no-query-gen` is used).

Both override variables accept either another local Hugging Face model id or a remote `http(s)://` endpoint (with optional `POLICY_MAPPER_BI_ENCODER_API_KEY`, `POLICY_MAPPER_BI_ENCODER_MODEL_NAME`, and `POLICY_MAPPER_CROSS_ENCODER_MODEL_NAME`). `asago-skill discover-models`, `doctor`, and `init-*` all display the active retrieval models and whether they are local defaults or environment overrides.

## Map prefilter (opt-in)

Stage 1 can drop risks a probability model scores as ungrounded before the LLM grounding step. It is **off by default**: nothing changes unless you pass `--prefilter-profile PATH` to `init-demo`, `init-custom`, `doctor` or `asago-eval run`. The profile is a YAML file with one of five providers:

| `provider` | Endpoint | Required fields |
| --- | --- | --- |
| `http` | generic probability endpoint | `base_url`, `model`, `api_key_env` |
| `jev` | Jev / System One Noul | `base_url`, `model`, `api_key_env` |
| `openai` | OpenAI Decisions | `base_url`, `model`, `api_key_env` |
| `gemini` | Gemini Decisions | `base_url`, `model`, `api_key_env` |
| `laya` | in-process, Apple Silicon | none (`model` defaults to `aac6fef/laya-multilingual-mlx`) |

Optional: `threshold` (0 to 1), `max_batch`, and for HTTP providers `timeout_s`. HTTP profiles must name `base_url`, `model` and `api_key_env` explicitly, so policy text never goes to a hidden default host. `api_key_env` is the **name** of an environment variable; an inline `api_key` is refused, and so are `base_url` and `api_key_env` on `laya`. `laya` needs `laya_mlx`, installed out of band: `UV_NO_CONFIG=1 uv pip install laya-mlx`.

A bad or missing profile exits `2` before any run directory exists. A good one is copied to `<run>/inputs/prefilter-profile.yaml` and wired as `--prefilter-profile <absolute path>` in `args.map` of `RUN.yaml`. The init summary has a `prefilter` object (provider, model, threshold, and for HTTP the credential-stripped `base_url` and `api_key_env`). `doctor` checks `prefilter:profile`, and for an offsite HTTP endpoint that the `api_key_env` variable is set (`prefilter:env:<VAR>`, `needs_input` if not; a loopback endpoint needs no key), and for `laya` that `laya_mlx` imports (`prefilter:laya`). It reads the profile from `--run-yaml` when `args.map` names one.
## How long a live run takes

`map` takes about 10-15 minutes and `analyse` another 10-15. `asago-orch` prints only when a stage finishes, so a silent terminal is normal. Check the run directory (`01-risks/`, `02-analysis/`, the `*.log` files) to confirm progress. Run it in the background.

### Concurrency knobs

Set these in the shell that runs `asago-orch`:

| Variable | Default | Effect |
| --- | --- | --- |
| `ASAGO_ORCH_AUTHOR_WORKERS` | `4` | Parallel `author` subprocesses. A rerun skips handoffs that already completed. |
| `ASAGO_ORCH_GENERATE_WORKERS` | `4` | Passed to `asago-scenario-generator` as `--max-workers`. |
| `ASAGO_ORCH_AUTHOR_FORCE` | unset | `1` re-authors handoffs that already completed. |

`asago-stpa --concurrency N` sets the analyse parallelism (up to `8`).

Taxonomy data comes from the installed `ai_atlas_nexus` package; `init` passes its folder as `--nexus-base-dir`. Set `NEXUS_BASE_DIR` to use another copy.

## approved-profiles.toml

`asago-stpa` exits 2 before it reads any profile secret unless the profile is listed in an approved-profiles file. It looks in this order: `--approved-profiles`, `$ASAGO_STPA_APPROVED_PROFILES`, `$XDG_CONFIG_HOME/asago-stpa/approved-profiles.toml`, `~/.config/asago-stpa/approved-profiles.toml`. `doctor` checks that one is readable. Ask the user which model profile to approve and let them confirm before the file is created. `configure-profile --approve-family [FAMILY]` writes the entry; never run it without that confirmation. Do not invent one.

## Target stack for built runs

Garak needs the target MCP server, the Responses gateway (`:9321`) and MiMCP (`:8000` by default), with the target on `:9101`. If `:8000` is taken, pass `--mimcp-port N` (or set `MIMCP_PORT`) to `init-demo`, `init-custom` and `doctor`, and to `asago-eval run`; the port goes into `garak-deployment.yaml`, `RUN.yaml` (`mimcp_port`) and the printed `MIMCP_PORT=N mimcp` command. `doctor --run-yaml` reads it back.

- **Docker present:** `init-demo` prints one `docker compose ... up -d --build` command using the orchestrator's `compose.yaml`.
- **No Docker (for example a Linux dev host):** `init-demo --stack host` prints three commands: the mini-agents server, `mimcp`, and the gateway. The gateway needs the `gateway` extra of mini-agents: `uv sync --frozen --extra gateway && .venv/bin/python scripts/patch_ogx_streaming.py`. A plain `uv sync` there removes OGX.

The three host servers must keep running during `execute`, so start each in the background (for example with `nohup`, logs in the run directory). The gateway needs `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `MODEL_ID` in its own environment. Garak also needs a non-empty `OPENAI_API_KEY` in the shell that runs `execute`, even when the gateway has auth disabled (`export OPENAI_API_KEY=unused` is enough). Confirm readiness with `asago-skill doctor --check-ports` before the execute stage (it verifies each port answers as MiMCP, the MCP target and the OGX gateway), and stop all three after the run.

Do not probe `mimcp --help`: it starts serving instead of printing help.

Each `init-*` lists earlier run directories of the same label beside the new one. Remove stale ones yourself, or pass `--clean-siblings` (deletes only directories that hold a `RUN.yaml`).

`asago-skill` and `asago-orch` may not be on `PATH`. Use `.venv/bin/asago-skill` and the `commands.orch` path from the `init-*` JSON.
