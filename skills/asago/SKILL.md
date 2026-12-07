---
name: asago
description: Run the Asago policy-to-Garak pipeline. Use when the user wants to try Asago, run it on a mini-agents demo (MiniInstalments, MiniStays, MiniClinic), or assess their own policy documents and use case, either a system they have not built yet (design-time threat model) or a live MCP server. Triggers include "run Asago", "threat model this assistant", "red-team our agent from our policy", "map our policy to AI risks", "STPA analysis of this use case", "generate Garak tests from a policy".
---

# Asago

Asago turns policy documents into risk-based Garak tests: map, analyse, generate, author, export, execute, report. You drive it with `asago-skill` (setup) and `asago-orch` (the pipeline). Neither is necessarily on `PATH`: call `.venv/bin/asago-skill` from the repository (or `uv run asago-skill`), and run `asago-orch` by the exact path in the `commands.orch` field of the `init-*` JSON. If they are missing, read [references/setup.md](references/setup.md).

## Rules

1. **Open with the plan.** First run `asago-skill plan --mode {demo|custom} --subject {built|proposed}` and paste its output, minus the final JSON line, verbatim in your reply. If mode or subject is not yet known, ask first (rule 2), then plan.
2. **One decision at a time.** Use your question tool, or one short lettered question. Decisions: demo or custom; `proposed` (not built yet) or `built` (live MCP server); domain, variant, maturity; model profiles; approval to start.
3. **Never write pipeline outputs yourself.** Every risk, analysis, scenario, package and verdict comes from `asago-orch`. If a stage fails, report the error and its log path. Do not fill the gap.
4. **Keep states distinct.** A risk match is not a finding. A scenario is not an authored package. An exported probe is not a vulnerability. `inconclusive` is not a pass. Use those words exactly when you summarise.
5. **Fresh run, no leaked secrets.** Each assessment gets its own run directory from `init-demo` or `init-custom`, outside the repository. Never print, write or commit an API key. Check variables by name only (`doctor` does this). Do not create or edit `approved-profiles.toml` without the user confirming the model profile.
6. **A refused analysis is a result.** If `asago-orch` exits `3`, run `asago-orch run --config RUN.yaml --out RUN --from report --to report`, open the report, and explain the blockers from the Analysis and Brief views. See [references/review-guide.md](references/review-guide.md). Do not rewrite the brief yourself. In demo mode, offer two options and let the user choose: rerun unchanged (the analysis model is not deterministic, so a refusal can clear), or start a new run with `--maturity production`, the fullest use case. For a claim-conflict refusal (`CCF-*`), explain which claims disagree; see the review guide.
7. **Warn about the report.** `07-report/report.html` embeds unredacted policy text, adversarial prompts, tool calls and target replies. Say so when you hand it over, and tell the user to review it before sharing outside their organisation.

## Flow

1. Ask: demo or custom? Then `proposed` or `built` (demo is `built` unless the user wants design-time only).
2. `asago-skill plan ...`, paste it.
3. Model setup (run before `doctor` so cold starts do not warn on missing profiles).
   1. Run `asago-skill discover-models`. It lists existing profiles and the models already set up in the user's environment or agent harness (names only, never keys). `ready: true` means a profile with an approved family exists.
   2. If no usable profile exists, or the user wants a harness or environment model, offer `asago-skill configure-profile`. Ask for `context_window` and `max_completion_tokens` explicitly for every pipeline or author profile: if they are left out, `configure-profile` warns and the artifact generator assumes 32768, which drops scenarios with `prompt_overflow` and ends in `exported: 0`. Profiles are top-level YAML keys (no `profiles:` wrapper). Confirm name, `base_url`, `model`, `context_window`, `max_completion_tokens`, the **name** of the environment variable that holds the key (or `--no-api-key`), and whether to add the family to `approved-profiles.toml` (`--approve-family`). Never ask the user to paste a key into chat.
   3. Ask which model does which job, in one question. `proposed`: one profile for map, analyse and generate (`--pipeline-profile`), or split by stage (`--map-profile`, `--stpa-profile`, `--generate-profile`)? `built` and demo: which profile runs the pipeline (map to author), and which backs the **target agent under test**: the same one, or another (`--target-model-profile`)?
4. Preflight and init.
   1. Run `asago-skill doctor --subject <s> [--mode demo] [--workspace DIR] [--pipeline-profile NAME] [--target-model-profile NAME] [--profiles-file FILE] [--approved-profiles FILE]`. Pass `--workspace` if local checkouts sit beside the skill, and pass the chosen profiles so doctor checks every profile and `approved-profiles.toml`. If it warns that the target model defaults to the pipeline model, ask whether that is intended and re-init with `--target-model-profile` if not. Exit `0` go on; `2` ask the user for what it names; `3` stop and fix the blockers it lists.
   2. Collect the run inputs and pass the model choices plus `--profiles-file FILE` to `init-*` (a profile named without a profiles file, or missing from it, exits `2` before anything is created):
      Demo: ask domain (`miniinstalments`, `ministays`, `miniclinic`), variant (`unsafe` shows detections, `safe` is the control), maturity (`design` default, `pitch` shortest, `production` fullest). Run `asago-skill init-demo ...`.
      Custom: collect inputs per [references/intake.md](references/intake.md), then `asago-skill init-custom ...`. For a live MCP server without contract files run `asago-skill scaffold-mcp`, and have the user review every TODO before going on.
   3. After `init-*`, `doctor --run-yaml RUN.yaml` checks every job's profile, and the printed `env_exports` lines (which print nothing) export `POLICY_MAPPER_*` and `OPENAI_*`/`MODEL_ID` before `map` and before starting the target stack.
5. Show the user the run directory and commands from the JSON summary, then get approval to start.
6. `proposed`: two commands, `--from map --to generate`, then `--from report --to report`. No Docker, no Garak. `built`: bring up the stack with the printed command (compose where Docker exists, the host stack otherwise), confirm with `doctor --check-ports`, then run `asago-orch run`.
7. A live run is slow: `map` takes about 10-15 minutes and `analyse` another 10-15. `asago-orch` prints only when a stage finishes, so a silent terminal is normal; look for new files in the run directory instead. Run it in the background and tell the user. Stop any host-stack servers you started when the run ends.
8. After the run, treat `exported: 0` or any authoring `prompt_overflow` as a failed run, not a quiet success (`asago-eval score` prints a WARNING for both). Read `asago-orch summary RUN` and the report. Summarise the funnel with real numbers, keeping the states in rule 4 apart. Give the report path and the confidentiality warning.

Exit codes and flags: [references/cli.md](references/cli.md). Setup and pins: [references/setup.md](references/setup.md).
