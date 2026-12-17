# asago-eval CLI

Every command prints a human summary and ends with one JSON line. `--json` prints only the JSON line.

Run the installed binary (`.venv/bin/asago-eval`); it is not on `PATH` by default.

Exit codes: `0` done, `3` input error (missing run, unknown domain, no score file) or, for `run`, at least one `asago-orch` refusal (`analyse` exit 3) and no failure, `1` a stage or the scoring failed (wins over 3).

## score

```
asago-eval score --run-dir PATH [--domain miniinstalments|ministays|miniclinic] [--variant unsafe|safe]
                 [--risk-keys-dir DIR] [--mini-agents-dir DIR] [--out DIR] [--violations-file FILE] [--json]
```

Writes `eval-score.json` and `eval-score.md` to `--out` (default: the run directory). The domain and variant are read from `RUN.yaml` when omitted. `--risk-keys-dir` falls back to `$ASAGO_EVAL_RISK_KEYS_DIR`, `--mini-agents-dir` to `$ASAGO_EVAL_MINI_AGENTS_DIR`. Without a mini-agents checkout, invariant coverage is skipped; without keys, Stage 1 group scoring is skipped.

## run

```
asago-eval run [--domain miniinstalments|ministays|miniclinic|all] [--variants unsafe|safe|both]
               [--maturity pitch|design|production] [--out-root DIR] [--workspace DIR]
               [--mini-agents-dir DIR] [--risk-keys-dir DIR] [--mimcp-port N] [--profile P | --pipeline-profile P]
               [--map-profile P] [--stpa-profile P] [--generate-profile P] [--author-profile P]
               [--target-model-profile P] [--profiles-file FILE]
               [--approved-profiles FILE] [--garak-cmd CMD]
               [--stack auto|compose|host] [--nexus-base-dir DIR] [--model-id ID]
               [--generations N] [--orch-cmd CMD] [--paired] [--from-shared-run DIR]
               [--manage-host-stack] [--swap-hook CMD] [--label L] [--json]
```

For each domain and variant: writes `<out-root>/<label>-<domain>-<variant>/RUN.yaml` and a copy of the case's Garak deployment, starts the target (`compose`) or assumes it is running (`host`), runs `asago-orch run` in a clean subprocess, then scores. The run directory and `RUN.yaml` hold no key or invariant path, and the child environment holds no `ASAGO_EVAL_*` variable. `--workspace` resolves tools to each checkout's `.venv/bin`; without it, tools come from `PATH` or from the `commands:` you add later. Orch exit 0 and 3 are both scored.

`--profile` (alias `--pipeline-profile`) is the default profile of map, analyse, generate and author; `--map-profile`, `--stpa-profile`, `--generate-profile` and `--author-profile` override one stage. `--profiles-file` (alias `--stpa-profiles`) is the profiles file for all of them. The map profile becomes `POLICY_MAPPER_*` in the `asago-orch` child (an explicit `--map-profile` replaces variables already exported; otherwise only unset ones are filled). `--target-model-profile` sets `MODEL_ID`, `OPENAI_BASE_URL` and `OPENAI_API_KEY` for the target stack (compose, `--manage-host-stack`, `--swap-hook`, paired or not) and the Garak `target_name`; `--model-id` wins, then `$MODEL_ID`, then the pipeline profile's model. The values go to child processes only and never into `RUN.yaml`, the run directory or the summary. `--model-id` falls back to `$MODEL_ID`; `--generations` defaults to 2. With `--stack host` the copied Garak deployment points at `127.0.0.1` instead of the compose service names.

**Paired mode.** `--paired` (only with `--variants both`, else exit 3) runs `asago-orch --from map --to export` once into `<label>-<domain>-shared` with a neutral `target_name`, copies `01-risks` to `05-garak-scenarios` plus `run.json` and `summary.json` into `<label>-<domain>-unsafe` and `-safe`, and runs `--from execute --to report` in each with `MINI_AGENTS_UNSAFE` set to 1 or 0. Both are scored and `<label>-<domain>-compare.{md,json}` is written with `"paired": true`. If the shared plan exits 3 the shared directory is scored, no variant runs, and the command exits 3. Switching targets: `--stack compose` restarts compose per variant; `--stack host` needs `--manage-host-stack` (needs `--workspace` or `--mini-agents-dir`; without a workspace it uses the checkout's `.venv` Python if present, else the current one, and the `garak-env` next to this checkout; starts and always stops the three services, logs in `<out-root>/stack-logs`) or `--swap-hook CMD`. `--from-shared-run DIR` skips the plan and reuses `DIR` after checking it holds no key or invariant files; use it with one `--domain`. Paths recorded inside the copied artifacts still point at the shared directory.

The JSON summary also holds `model_assignments` (profile names per job, `target_defaulted_to_pipeline`) and `models`. It lists each run with `orch_exit_code`, `refused` (true on exit 3), `score` and any `score_error`; `status` is `ok`, `refused` or `error`. A refused `analyse` is not a crash: retry with a fresh `--label`.

Host-stack and environment requirements are in `SKILL.md`. A run takes about 30-60 minutes per domain and variant, with quiet stdout.

## compare

```
asago-eval compare SCORE_OR_RUN_DIR... [--out PREFIX] [--json]
```

Takes `eval-score.json` files or directories that contain one. Prints a Markdown table of headline metrics with the delta against the first column, and writes `PREFIX.md` and `PREFIX.json` when `--out` is given. When two runs of the same domain realised scenario counts more than 20% apart, `compare.md` and the JSON `notes` say that Stage 6 deltas include run-to-run STPA variance.
