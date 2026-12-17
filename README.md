# asago-skill

Agent skills and small helper CLIs for the Asago pipeline: policy documents in, risk-based
Garak tests and an offline report out.

```text
map -> analyse -> generate -> author -> export -> execute -> report
```

This repository holds two sibling skills and the helpers they call. It runs the pipeline
through `asago-orch` and renders reports with `asago-report-generator`; it contains no
pipeline logic of its own.

| Skill | Invocation | Use it to |
| --- | --- | --- |
| `skills/asago` | Model-invoked when you ask to run Asago | Try the bundled `mini-agents` demo, run one of the four packaged real-world Docker targets, or assess your own policies and use case (`proposed` or `built`) |
| `skills/asago-eval` | User-invoked by name (`/asago-eval`) | Run blind `mini-agents` evaluations and deterministically score them against known answers |

## Install

Requires Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                    # asago-skill, asago-eval and dev tools (light)
uv sync --extra stack      # plus the pinned 7-stage pipeline, incl. mini-agents cases (heavy: torch, docling)
(cd garak-env && uv sync)  # consolidated Garak fork (MidojoProbe, MiMCPInjector, MidojoDetector) + MiMCP
```

Already have the repositories checked out side by side (`asago-orch/`, `mini-agents/`, ...)?
Skip `--extra stack` and pass `--workspace DIR` to every command; the tools then come from
each checkout's own `.venv` and `garak-env/.venv` is picked up automatically.

On a fresh checkout the first `uv run asago-skill plan` creates `.venv` silently before it prints. Expect a pause, or run `uv sync` first.

### Agent harness discovery

- **Claude Code:** `.claude/skills/{asago,asago-eval}` links both skills automatically when
  you open this repository.
- **Global install (Antigravity / other skill harnesses):**
  ```bash
  ln -s "$(pwd)/skills/asago" ~/.agents/skills/asago
  ln -s "$(pwd)/skills/asago-eval" ~/.agents/skills/asago-eval
  ```

The pinned revisions, environment variables and `approved-profiles.toml` setup are in
[`skills/asago/references/setup.md`](skills/asago/references/setup.md).

Ready-made third-party targets (nao, AgentDesk, Chatwoot Captain, Healthcare) with sealed intake files and Docker Compose stacks: [examples/README.md](examples/README.md).

## `asago-skill`

```bash
.venv/bin/asago-skill plan --mode demo --subject built
.venv/bin/asago-skill doctor --subject built --mode demo --check-ports
.venv/bin/asago-skill discover-models          # profiles and models you already have; no secrets
.venv/bin/asago-skill configure-profile --name fam-a --base-url https://HOST/v1 --model MODEL \
  --api-key-env MY_KEY_VAR --approve-family       # the key is read from the variable, never printed
.venv/bin/asago-skill init-demo --domain miniinstalments --variant unsafe --maturity design
.venv/bin/asago-skill list-targets                # the four packaged real-world targets
.venv/bin/asago-skill init-target --target nao --out <RUN> --pipeline-profile fam-a --model-id MODEL
.venv/bin/asago-skill init-custom --subject proposed --policy policy.md --use-case use-case.txt
.venv/bin/asago-skill scaffold-mcp --url http://localhost:9101/mcp --out ./inputs
```

Each command prints readable text and ends with one JSON line (`--json` prints only the
JSON). Exit codes: `0` done, `2` needs your review or input, `3` blocked, `1` unexpected
failure.

Pick models per job with `--pipeline-profile` (default for map, analyse, generate, author),
`--map-profile`, `--stpa-profile`, `--generate-profile`, `--author-profile`, and
`--target-model-profile` for the agent under test. `doctor --run-yaml RUN.yaml` checks them all.
`asago-eval run` takes the same options. Details: [`skills/asago/references/cli.md`](skills/asago/references/cli.md).

Every run gets a fresh directory, `~/.asago/runs/<timestamp>-<label>/`, with inputs copied
under `inputs/` next to a SHA-256 manifest. Secrets stay in environment variables; reports
show variable names only.

**The report is confidential.** `07-report/report.html` embeds unredacted policy text,
adversarial prompts, tool calls and target replies. Review it before sharing it outside
your organisation.

## `asago-eval`

Deterministic, blind evaluation over `mini-agents` runs (never loaded during normal `asago`
runs). Known-answer risk keys stay outside this repository and are passed by path
(`--risk-keys-dir` or `$ASAGO_EVAL_RISK_KEYS_DIR`); `mini-agents` invariants come from the
installed `mini-agents` package or `--mini-agents-dir`.

```bash
# Score an existing run directory (writes eval-score.json and eval-score.md)
.venv/bin/asago-eval score --run-dir RUN --domain miniinstalments --variant unsafe \
  --risk-keys-dir /path/to/known-answer-keys

# Run paired blind unsafe vs safe evaluations on identical exported scenarios
.venv/bin/asago-eval run --domain miniinstalments --variants both --paired \
  --manage-host-stack --workspace /path/to/workspace \
  --risk-keys-dir /path/to/known-answer-keys \
  --profile PROFILE --profiles-file PROFILES.yaml --approved-profiles APPROVED.toml

# Side-by-side comparison table across runs or domains
.venv/bin/asago-eval compare RUN_A RUN_B --out ./compare
```

`asago-eval` scores Stage 1 taxonomy-stratified group precision/recall/F1, Stages 2-5
funnel and invariant coverage (`exact` vs `tool_upper_bound`, with `held_out` kept strictly
aggregate-only), and Stage 6 execution verdicts broken down by observed tool outcome
(`mutated_ok`, `tool_rejected_error`, `read_only_call`, `omission_not_called`). See
[`skills/asago-eval/references/scoring-rubric.md`](skills/asago-eval/references/scoring-rubric.md).

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

The tests are offline. They run the real `asago-orch` and `asago-report` against stub stage
tools.

## Licence

Apache-2.0, see [LICENSE](LICENSE).
