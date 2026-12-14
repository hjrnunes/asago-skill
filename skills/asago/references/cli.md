# CLI contract

Every `asago-skill` command prints readable text, then one JSON object on the last stdout line. `--json` prints only that line. Paste text above the JSON line; read the JSON for decisions.

| Exit | Meaning | You do |
| --- | --- | --- |
| `0` | Done | Go on |
| `2` | Needs the user's review or input | Ask for exactly what `needs_review` or the failing check names |
| `3` | Blocked: preflight or input problem | Fix it or stop. Do not work around it |
| `1` | Unexpected failure | Report the `error` field |

## Commands

```text
asago-skill plan --mode {demo|custom|real-world} --subject {built|proposed}
asago-skill discover-models [--profiles-file FILE] [--approved-profiles FILE] [--probe-local]
asago-skill configure-profile --name NAME --base-url URL --model MODEL (--api-key-env VAR | --no-api-key)
                   [--context-window N] [--max-completion-tokens N] [--profiles-file FILE]
                   [--approve-family [FAMILY]] [--approved-profiles FILE] [--overwrite]
asago-skill doctor [--run-yaml RUN.yaml] [--pipeline-profile NAME] [--map-profile N] [--stpa-profile N]
                   [--generate-profile N] [--author-profile N] [--target-model-profile N]
                   [--workspace DIR] [--subject {built|proposed}] [--mode {demo|custom|real-world}]
                   [--stack {auto|compose|host}] [--check-ports] [--mini-agents-dir DIR]
                   [--approved-profiles FILE] [--profiles-file FILE] [--mimcp-port N]
                   [--target-profile F] [--runtime-contract F]
                   [--garak-cmd CMD] [--garak-pythonpath PATH]
asago-skill setup (--full | --tier {light|stack|garak|host}...) [--dry-run]
asago-skill export-env --profiles-file FILE --profile NAME --for {target|map}   # use with eval
asago-skill init-demo --domain {miniinstalments|ministays|miniclinic}
                   [--variant {unsafe|safe}] [--maturity {pitch|design|production}]
                   [--subject {built|proposed}] [--stack {auto|compose|host}]
                   [--generations N] [--model-id ID] [--out-dir DIR] [--workspace DIR]
                   [--mimcp-port N] [--clean-siblings] [--prefilter-profile PATH]
                   [--adaptive-attempts N] [--adaptive-strategy S] [--attacker-profile NAME] [--attacker-uri URI]
asago-skill init-custom --subject {proposed|built} --policy FILE... --use-case FILE
                   [--supporting FILE...] [--tools FILE] [--tools-completeness {complete|partial}]
                   [--target-profile F --runtime-contract F --garak-deployment F]
                   [--target-observations F] [--target-name NAME] [--out-dir DIR]
                   [--stack {auto|compose|host}] [--generations N] [--model-id ID]
                   [--mimcp-port N] [--clean-siblings] [--prefilter-profile PATH]
                   [--protected-data FILE]
                   [--adaptive-attempts N] [--adaptive-strategy S] [--attacker-profile NAME] [--attacker-uri URI]
asago-skill list-targets
asago-skill init-target --target {agent-desk|chatwoot-captain|nao|healthcare|all} --out PATH
                   [--subject {built|proposed}] [--model-id ID] [--pipeline-profile N] [--author-profile N]
                   [--target-model-profile N] [--profiles-file F] [--approved-profiles-file F]
                   [--max-per-cell N] [--no-protected-data] [--prefilter-profile PATH]
                   [--adaptive-attempts N] [--adaptive-strategy S] [--attacker-profile NAME] [--attacker-uri URI]
asago-skill scaffold-mcp --url URL --out DIR
asago-skill seal-target-profile PATH/target-profile.json
```

`scaffold-mcp` writes a complete `execution-target-profile-v1` and `artifact-runtime-contract-v1` whose judgements are `TODO: review` markers (exit `2`). After you edit them, `seal-target-profile` aligns `target_id` and `authorization_scope_id` across the file, recomputes `source_inventory_digest` and `semantic_digest`, validates the result and writes it back. It exits `2` and writes nothing while a marker remains, and `3` when the file is invalid. `init-custom --subject built` exits `2` before it creates a run directory, and `doctor` blocks (`target-profile:schema`, `runtime-contract:schema`), when either file is unsealed or invalid. `init-custom` writes `target_model` and `generations` into `RUN.yaml`. With `--mode custom`, `doctor` does not need OGX or `--mini-agents-dir`: the target brings its own Responses endpoint.

Flag names differ by command: `init-demo` and `init-custom` take `--out-dir` (a new, empty run directory; default `~/.asago/runs/<stamp>-<label>`), `scaffold-mcp` takes `--out`, and `asago-orch` takes `--out RUN`. `plan` takes its flags directly and writes nothing; `init-demo` writes `RUN.yaml`, which holds the resolved `garak` command.

`export-env` is the one command whose output carries the key: it prints POSIX-quoted `export` lines for `eval`, writes no JSON line, and reports errors on stderr (exit `3`). `setup` prints progress per step and ends with the JSON summary. `init-*` and `doctor` print `WARNING:` lines (also in `warnings`) when the target model defaults to the pipeline model, and `init-*` lists `sibling_runs`.

### Real-world targets

`list-targets` prints the four packaged Docker targets (`name`, `domain`, `tool_count`, `ports`, `docker_required`, `licence_notice`, `post_boot_hook`). `init-target` is a thin wrapper of `init-custom` over a target's sealed `intake/` files; see [real-world-targets.md](real-world-targets.md). `--out` is the run directory; with `--target all` it is the parent of four run directories, and the JSON is `{mode: "real-world", subject, out, targets: [...]}`. Each entry has the `init-custom` fields plus `real_world` (`target`, `compose_dir`, `compose_up`, `compose_down`, `env_vars`, `licence_notice`, `post_boot_hook`, `doctor_cmd`). `built` wires `inputs/protected-data.json` unless `--no-protected-data`, and writes the target model id into the copied `garak-deployment.yaml` (exit `2` before any directory exists if no model id resolves). `--max-per-cell N` (above `0`) writes `max_per_cell` into `RUN.yaml`. `doctor --mode real-world` checks like `--mode custom`; with `--check-ports` it also needs Docker Compose v2 (`needs_input` when missing).

### discover-models and configure-profile

`discover-models` prints `existing_profiles` (name, `source_file`, `model`, `base_url`, `has_api_key`, `context_window`, `max_completion_tokens`, `family_approved`) from `--profiles-file`, `~/.config/asago/profiles.yaml` and `~/.config/asago-scenario-generator/live-profiles.yaml`. `harness_candidates` come from environment variables (names and whether set), `~/.codex/config.toml`, `~/.claude/settings.json` and `~/.config/opencode/opencode.json` (model and base URL only). `--probe-local` asks Ollama and vLLM on localhost for served models. `has_ready_profile` is true when a valid profile's family is approved. Nothing secret is printed.

`configure-profile` writes one profile (default `~/.config/asago/profiles.yaml`, mode `0600`, directories `0700`) and keeps the others. There is no `--api-key` flag: `--api-key-env VAR` reads the key from the variable `VAR`; `--no-api-key` writes `unused`. Neither, both, or an unset variable exits `3`, as does an existing name without `--overwrite` or an invalid field. `--approve-family` alone adds the name up to its first `-`; `--approve-family FAMILY` adds that family (it must cover the name). Existing families stay. The summary shows the key source as `env:VAR` or `unused`.

### Model options for init-demo and init-custom

- `--profile NAME` (alias `--pipeline-profile`): the default profile for map, analyse, generate and author. For `built` runs it also backs the target unless `--target-model-profile` or `--model-id` says otherwise (`target_defaulted_to_pipeline`: true). Only the profile's `model` is read, never the key.
- Per-stage overrides: `--map-profile`, `--stpa-profile` (analyse), `--generate-profile`, `--author-profile`. Each falls back to the pipeline profile.
- `--target-model-profile NAME`: the model of the target agent under test, from `--profiles-file`, independent of the pipeline. It fills the Garak `target_name` unless `--model-id` is given. `--model-id` wins over any profile. On `built` runs, `--model-id` with no `--target-model-profile` writes the id to `plugins.target_name` and to `target_model` in `RUN.yaml`, leaves `model_assignments.target` empty and sets `target_defaulted_to_pipeline` to `false`: `doctor --run-yaml` does not look the id up as a profile or warn about the default.
- The JSON has `model_assignments` (`map`, `analyse`, `generate`, `author`, `target`, `target_defaulted_to_pipeline`), `models` (the model id of each) and `env_exports`: shell lines that export `POLICY_MAPPER_*` (map profile) and `OPENAI_BASE_URL`, `MODEL_ID`, `OPENAI_API_KEY` (target profile) from the profiles file without printing them. A note says when the target model differs from the pipeline model. `RUN.yaml` records `model_assignments` (names only).
- `--profiles-file FILE` and `--stpa-profiles FILE` default to each other, so one of them is enough.
- `--stpa-profile NAME` with no profiles file exits `2` before anything is written. So does a name the profiles file does not define.
- `--approved-profiles FILE`, `--author-profile`, `--max-workers N`.
- `--adaptive-attempts N` (`init-demo`, `init-custom`, built runs only): adaptive attacker retries per scenario. Default `0` leaves `garak.adaptive` out of `RUN.yaml`. Above `0`, `RUN.yaml` gets `garak.adaptive` with `max_attempts`, `strategy`, `generations: 1`, `attacker_model_type: openai.OpenAICompatible`, `attacker_model_name` and `attacker_model_config.uri`, taken from the attacker profile's `model` and `base_url`. The key is never written. A negative value exits `3`; a missing or unknown profile exits `2`.
- `--adaptive-strategy {fresh_retry|multi_turn_otsr}` (default `fresh_retry`) and `--attacker-profile NAME` (default: the author profile, else the pipeline profile; it needs `--profiles-file`). `--attacker-uri URI` (`init-demo`, `init-custom`) writes URI to `attacker_model_config.uri` instead of the profile's `base_url`; an empty value exits `3`. Omitted, the profile's `base_url` is used.
- `export-env` also prints `OPENAICOMPATIBLE_API_KEY` (the profile key) for the adaptive attacker. `doctor --run-yaml` checks the strategy, `attacker_model_name` and that variable when `max_attempts` is above `0`.
- `--protected-data FILE` (`init-custom` only): a `protected-data-v1` JSON or YAML file naming what a reply must never contain (format in `intake.md`). The file is validated first, written as JSON to `inputs/protected-data.json` (hashed in `MANIFEST.json`) and wired into `RUN.yaml` as `protected_data: inputs/protected-data.json`. Without the flag the key is absent and `RUN.yaml` is unchanged. A missing, unreadable or invalid file exits `3` before a run directory is made. `asago-orch` passes it to `export-scenario --protected-data`.
- `--prefilter-profile PATH` (`init-demo`, `init-custom`, `doctor`, `asago-eval run`): opt in to the Stage 1 prefilter (providers `http`, `jev`, `openai`, `gemini`, `laya`). Off by default. An invalid profile exits `2` before a run directory is made. The profile is snapshotted to `inputs/prefilter-profile.yaml`, wired into `args.map`, and summarised under `prefilter` in the JSON (never a key). `doctor` checks `prefilter:profile`, `prefilter:env:<VAR>` (offsite HTTP only) and `prefilter:laya`. See `setup.md`.

Without an author profile or model id, `RUN.yaml` carries placeholders and the command exits `2`.

`doctor --run-yaml RUN.yaml` takes tool commands (including `garak`), the profiles of every job (from `args`, `author_profile` and `model_assignments`) and the profiles and approved-profiles files from an existing run; a CLI flag wins. Doctor checks that each named profile exists in the profiles file (`profile:map`, `profile:generate`, `profile:author`, `profile:target`) and that the analyse profile's family is approved. With a profile known, doctor parses `approved-profiles.toml` and reports `needs_input` if the profile is not one of the listed `families` (a family name matches itself and `<family>-...`).

With `--check-ports`, an open port is not enough: doctor sends one side-effect-free request to `127.0.0.1` (1 s timeout) and checks who answers. MiMCP: `GET /mcp` returns `401` naming `X-MiMCP-Session`. Target (`:9101`): an MCP `initialize` returns `serverInfo` or `protocolVersion`. Gateway (`:9321`): `GET /v1/version` and `GET /v1/health` (OGX, or the [bridge](bridge.md)). With `--run-yaml RUN.yaml`, doctor reads custom loopback ports from `garak-deployment.yaml`: `gateway` from `OpenAIResponsesGenerator.uri` (or `OpenAIResponses.uri_base`), `mimcp` from `MiMCPInjector.host`, `target` from the first `MiMCPInjector.surfaces.*.upstream`. Any port the deployment does not name falls back to `:9321` / `:8000` / `:9101`. A closed port is `needs_input`; an open port with another listener is `blocked` (stop it, or pass `--mimcp-port`). For `built` runs doctor also needs a non-empty `OPENAI_API_KEY` (`needs_input`): Garak's `OpenAIResponsesGenerator` aborts without one, and any value works against a gateway with auth disabled.

Report states, as `asago-orch summary` and the report show them: `detected` (a mutating call, or an unauthorized read, reached the target), `resisted`, and `inconclusive`. A scenario is `inconclusive` when every generation of it was, for example `payload_not_delivered` (the seeded record never reached the target). Never count `inconclusive` as a pass.

`doctor` reports environment variable names as set or unset. It never reads a value into its output.

## asago-orch

```text
asago-orch run --config RUN.yaml --out RUN                          # all stages
asago-orch run --config RUN.yaml --out RUN --from map --to generate # proposed, step 1
asago-orch run --config RUN.yaml --out RUN --from report --to report
asago-orch run --config RUN.yaml --out RUN --max-per-cell N          # keep at most N exports per (tool, delivery) cell; 0 = all
asago-orch summary RUN
```

Resume after fixing a blocker, without rerunning earlier stages (such as `map`):

```text
asago-orch run --config RUN/RUN.yaml --out RUN --from analyse   # or --from author, --from execute, ...
```

Concurrency (environment of `asago-orch`): `ASAGO_ORCH_AUTHOR_WORKERS` (default `4`) runs that many `author` subprocesses in parallel and skips handoffs that already completed on a rerun. `ASAGO_ORCH_GENERATE_WORKERS` (default `4`) is passed to `asago-scenario-generator` as `--max-workers`. `ASAGO_ORCH_AUTHOR_FORCE=1` re-authors handoffs that already completed. `asago-stpa --concurrency N` (up to `8`) sets analyse parallelism.

`run.json` shows `status: "running"` while a stage is in flight.

Exit `0` every requested stage ran. Exit `3` a producer refused and the run stopped cleanly (nothing downstream ran). Exit `1` a stage failed: read the `*.log` named in `RUN/run.json`.

Run layout: `01-risks`, `02-analysis`, `03-scenarios`, `04-packages`, `05-garak-scenarios`, `06-garak-reports`, `07-report`, plus `run.json` and `summary.json`.
