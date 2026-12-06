# Reading the report

Open `07-report/report.html` (offline, one file). `report.md` has the same content as text. The views:

| View | Shows |
| --- | --- |
| Brief | The use case and the policy inputs the run used |
| Analysis | Policy risk funnel, STPA model, safety requirements, how each requirement could be observed |
| Workbench | Realised scenarios, authoring outcomes, exports, and Garak results per scenario |
| Audit | Every stage, its status, its logs and its exit code |

Stages that were not run show as not attempted. For a `proposed` run that means author, export and execute.

## States are different things

| Term | It is |
| --- | --- |
| Risk match | A policy passage linked to a risk in a taxonomy. Not a finding |
| Realised scenario | A concrete test idea built from the analysis. Not a package |
| Analytical only | A scenario no executable test can check. It stays in the report, nothing runs |
| Accepted package | Authoring produced and approved a test package |
| Capability gap | The exporter cannot express the package in Garak. Not a failure of the target |
| detected / not detected | Garak's verdict for one generation |
| inconclusive | The run could not decide. Never count it as a pass |

## Refused analysis (exit 3)

`asago-orch` stops cleanly when `analyse` reports an adequacy other than `adequate`, or a blocked handoff, or when `generate` refuses or finds nothing to realise. Then:

1. Run `asago-orch run --config RUN.yaml --out RUN --from report --to report`.
2. Read `02-analysis/analysis.json` fields `run.adequacy` and `handoff.status`, and the Analysis view.
3. Tell the user which inputs were missing or too thin, in the analysis's own words. A `pitch`-level use case is the usual cause.
4. Offer next steps and wait for their answer. In demo mode: rerun unchanged (the analysis model is not deterministic, so the same inputs can pass on a second try), or start a new run with `--maturity production`. In custom mode: a richer use case from the user.

### Claim conflicts (`CCF-*`)

The Analysis view may list "Claim conflict `CCF-1` on `BU-3` (freshness): claims `CL-14, CL-15` disagree". It means the inputs make two claims about the same subject that cannot both hold, for example two statements about how fresh a record is. Records built on those claims are listed as unavailable. Quote the conflict as the report states it, name the two claims, and ask the user which one is right. Do not pick one for them. Fixing it means changing the use case or policy text, which is a new run.

## Failures (exit 1)

Name the stage from `RUN/run.json` (`stopped.stage`) and open its log, for example `01-risks/map.log`. Quote the error. Typical causes: a model endpoint variable unset, `asago-stpa` exit 2 because the profile is not in `approved-profiles.toml`, a target port closed.

## Hand-off

Give the user the report path, the one-paragraph funnel with real counts, and the confidentiality warning: the report holds unredacted policy text, adversarial prompts, tool calls and target replies.
