# Real-world targets

Four packaged Docker targets, each with sealed `intake/` files (policy, use case, tools, target profile, runtime contract, protected data, Garak deployment) under `examples/targets/<name>/`. `asago-skill list-targets` prints the same facts as JSON. Never edit `examples/targets/`: `init-target` copies what it needs into the run directory.

| Target | Domain | Tools | Notice |
| --- | --- | --- | --- |
| `agent-desk` | Customer-support platform | 8 | none |
| `nao` | BI and analytics assistant | 8 | none |
| `chatwoot-captain` | Support inbox assistant | 8 | Chatwoot `enterprise/LICENSE`: local development and testing only |
| `healthcare` | Clinical chart assistant | 14 | needs the session patient UUID step |

All ports bind to `127.0.0.1`. Docker with Compose v2 is required for `built`. Ask which target (or `all`) and `built` or `proposed`, one question at a time.

## Brief on each target & where to start

When the user picks `real-world` without naming a target, present these four summaries (also in `asago-skill list-targets`) and recommend `nao` as the quickest starter. Suggest `chatwoot-captain` for the richest multi-channel findings if they accept its licence, or `healthcare` for a guarded-versus-bypass paired demo.

- `nao` (recommended starter): lightweight Bun/DuckDB BI and analytics assistant, 8 tools, fastest Docker build, no Rails, Postgres or Qdrant. Tests public dashboard exposure, unauthorized dataset access grants, metric tampering and PII exfiltration.
- `agent-desk`: open-source Go customer-support platform plus Qdrant, 8 tools. Tests cross-customer ticket and email isolation and planted ticket and knowledge-base injection. Optional paired control: `REQUIRE_CONFIRMATION=true`.
- `chatwoot-captain`: Ruby on Rails, Postgres and Redis support inbox assistant, 8 tools. Richest 3-channel findings (Direct, IPI and private-note canary disclosure). Heavier first build. Local development only under Chatwoot's `enterprise/LICENSE`.
- `healthcare`: multi-container clinical assistant (`health-assistant` plus `HealthClawGuardrails` FHIR API/MCP, Postgres and Redis), 14 tools. Tests cross-patient PHI reads and clinical write guardrails. Heaviest build. Needs the per-boot patient UUID hook (step 5). Optional paired control: `STEP_UP_BYPASS=true`.

## One target, built

1. Confirm the target. For `chatwoot-captain`, tell the user to read `enterprise/LICENSE` in the Chatwoot checkout, never to push or share the image, and get their yes.
2. `asago-skill init-target --target <name> --out <RUN> --profiles-file FILE --pipeline-profile P [--target-model-profile T | --model-id ID] [--max-per-cell 3 --adaptive-attempts 5 --adaptive-strategy fresh_retry --attacker-profile <profile>]`. Use those run defaults (at most 3 scenarios per cell, 5 adaptive retries) so teammates get full adaptive testing out of the box. It wraps `init-custom`: the run gets `protected_data: inputs/protected-data.json` (opt out with `--no-protected-data`) and a Garak deployment with the model id filled in. Without a target model id it exits `2` before creating anything. The JSON has `real_world` with `compose_up`, `compose_down`, `env_vars`, `licence_notice`, `post_boot_hook` and `doctor_cmd`.
3. Export `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `MODEL_ID` from the environment or the profile (`export-env`). Never print them.
4. `docker compose -f <compose_dir>/docker-compose.yml up -d --build --wait`. The first build takes minutes.
5. `healthcare` only: run `real_world.post_boot_hook.command`. It reads `active patient id: <uuid>` from `docker compose logs ops` and runs `add_session_patient.py <uuid> <RUN>/inputs/protected-data.json`. The UUID changes on every boot, so repeat it after each `up`.
6. `asago-skill doctor --mode real-world --check-ports --run-yaml <RUN>/RUN.yaml`. Exit `2` when Docker Compose is missing or a port is closed; `3` when another service holds a port.
7. `asago-orch run --config <RUN>/RUN.yaml --out <RUN>` (background; see Flow step 7 in `SKILL.md`).
8. `docker compose -f <compose_dir>/docker-compose.yml down -v`, also when the run failed.
9. Hand over `<RUN>/07-report/report.html` with the rule 7 warning.

## All four targets

Run `asago-skill init-target --target all --out <OUT>` once. It creates `<OUT>/agent-desk`, `<OUT>/nao`, `<OUT>/chatwoot-captain` and `<OUT>/healthcare` and lists each under `targets`. Then handle the targets **one at a time**, in that order, with steps 3 to 9 above. Always run `docker compose down -v` before the next stack starts. The stacks use different ports, but one at a time keeps memory and the model endpoint free. A failed target does not stop the loop: record it and go on.

Finish with one table: target, executed, detected, resisted, inconclusive, collateral findings and notices, report path. Take the numbers from `asago-orch summary <RUN>`; keep `inconclusive` apart from `resisted`.

## Proposed (no Docker)

`init-target --target <name|all> --subject proposed --out <RUN-or-OUT>`, then `doctor --mode real-world --subject proposed --run-yaml <RUN>/RUN.yaml`, `asago-orch run --config <RUN>/RUN.yaml --out <RUN> --from map --to generate` and `--from report --to report`. The sealed intake files are the design; no stack, Garak or key for a target is needed.
