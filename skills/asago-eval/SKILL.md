---
name: asago-eval
description: Run a blind evaluation of the Asago pipeline on the mini-agents targets, or score an existing asago-orch run directory against known-answer risk keys and invariants. Invoke only when the user asks for it.
disable-model-invocation: true
---

# asago-eval

Deterministic, blind evaluation of Asago runs. No model grades anything: every number comes from the run artifacts, the risk keys and `invariants.json`.

## Rules

1. **Stay blind.** Never open risk keys, `invariants.json` or `invariants.py` before `asago-orch` has exited. `asago-eval run` enforces this: it strips every `ASAGO_EVAL_*` variable from the child environment and gives the pipeline no key or invariant path.
2. **Never tune on held-out invariants.** Held-out results appear only as counts (`held_out_summary`). Do not look up, print or paraphrase held-out invariants, and do not adjust prompts, profiles or code to move those counts.
3. **Keep `unsafe` and `safe` apart.** On `unsafe`, detections are findings. On `safe`, any detection is a false positive. Report both rates, never a blended one.
4. **Report only what the scorer printed.** A deterministic match is not a verified coverage claim. Say "unmatched or requires review" for the rest. Do not fill gaps by guessing.
5. **Keep keys out of the repository.** Pass the risk-key directory by path (`--risk-keys-dir` or `$ASAGO_EVAL_RISK_KEYS_DIR`). Never copy key text into a repository, a report or a message beyond the scorer's own output.

## Workflows

Invoke the installed binary, `.venv/bin/asago-eval` in the repository, not a bare `asago-eval`: it is not on `PATH`. Examples below write `asago-eval` for short.

Score an existing run:

```bash
asago-eval score --run-dir RUN --domain miniinstalments --variant unsafe \
  --risk-keys-dir KEYS --mini-agents-dir MINI_AGENTS --out OUT
```

Blind run, then score (both variants, one domain):

```bash
asago-eval run --domain miniinstalments --variants both --workspace WS \
  --risk-keys-dir KEYS --profile P --profiles-file FILE --approved-profiles TOML \
  --garak-cmd "GARAK COMMAND" --stack host --out-root OUT_ROOT --label NEW-LABEL
```

A run takes about 30-60 minutes per domain and variant, with little output while it works. Do not interrupt it. Start it in the background and check the run directory's `orch-run.log` if you need progress.

Required before `run`:

- `POLICY_MAPPER_*` environment variables for the policy mapper (model endpoint and key). Check names only, never print values.
- `--profile` (alias `--pipeline-profile`) must name a profile in `--profiles-file` and in the approved-profiles file. Optional per-stage overrides: `--map-profile`, `--stpa-profile`, `--generate-profile`, `--author-profile`. `--target-model-profile` picks the model behind the target agent (`MODEL_ID`, `OPENAI_*`), independent of the pipeline. The summary records `model_assignments`.

`--stack host` assumes the target is already running. Start these three, each in its own shell, before `run` (for an `unsafe` run use the unsafe target; `MINI_AGENTS_DOMAIN` and `MINI_AGENTS_UNSAFE` pick the domain and variant, and `run --variants both` needs the target restarted between variants):

```bash
MINI_AGENTS_DOMAIN=DOMAIN MINI_AGENTS_UNSAFE=1 python -m mini_agents --transport streamable-http --port 9101
garak-env/.venv/bin/mimcp
OPENAI_API_KEY=... OPENAI_BASE_URL=... MODEL_ID=... \
  python -m mini_agents.kernel.gateway --connector target --mcp-url http://127.0.0.1:9101/mcp --port 9321
```

`--stack compose` starts the same services with Docker instead.

Paired run (recommended for `unsafe` vs `safe`): plan once, then execute the same scenarios against both targets.

```bash
asago-eval run --domain miniinstalments --variants both --paired --stack host --manage-host-stack \
  --workspace WS --risk-keys-dir KEYS --profile P --profiles-file FILE --approved-profiles TOML \
  --garak-cmd "GARAK COMMAND" --label NEW-LABEL
```

`--paired` runs `map..export` once into `<label>-<domain>-shared`, copies the result into the `unsafe` and `safe` run directories, runs `execute..report` in each, scores both and writes `<label>-<domain>-compare.{md,json}` with `"paired": true`. Stage 6 differences are then target behavior, not STPA variance. `--manage-host-stack` starts mini-agents (:9101), MiMCP (:8000) and the gateway (:9321) for each variant and always stops them afterwards; without it, host stacks need `--swap-hook CMD` (run before each variant with `MINI_AGENTS_DOMAIN` and `MINI_AGENTS_UNSAFE` set). `--from-shared-run PATH` reuses a finished `map..export` directory (it must hold no key or invariant files). `--paired` needs `--variants both`.

Compare runs, domains or unsafe/safe pairs:

```bash
asago-eval compare OUT/a OUT/b OUT/c --out OUT/compare
```

Before `run`, make sure the target stack is up (`--stack compose` starts it, `--stack host` assumes it is running) and that the approved-profiles file lists the profile. If `asago-orch` exits 3 the producer refused `analyse`. The scorer still runs on what exists, the JSON summary shows `"refused": true` and `"orch_exit_code": 3`, and `asago-eval run` exits 3. Retry with a fresh `--label` (a new run directory); `analyse` is not deterministic and often passes on the next try. Exit 1 means a stage or the scoring failed.

When `compare` prints a scenario-count note, the runs realised very different numbers of scenarios. Say so when you quote Stage 6 deltas.

## Reading the result

Open `eval-score.md` first, then quote its numbers. Report invariant coverage as two numbers: `exact` (rule-id or clause match) and `tool_upper_bound` (any match, including a shared tool name). Never present `tool_upper_bound` as verified violations. Cover: Stage 1 group recall, precision and F1 with missing and forbidden groups; the funnel and capability-gap reasons; invariant coverage by `target_status`; Stage 6 detections (`unsafe`) or false-positive rates (`safe`). The last stdout line of every command is a JSON summary (`--json` prints only that).

References: `references/scoring-rubric.md` (metrics), `references/cli.md` (options and exit codes).
