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
asago-skill plan --mode {demo|custom} --subject {built|proposed}
asago-skill doctor [--run-yaml RUN.yaml] [--profile NAME | --stpa-profile NAME] [--workspace DIR] [--subject {built|proposed}] [--mode {demo|custom}]
                   [--stack {auto|compose|host}] [--check-ports] [--mini-agents-dir DIR]
                   [--approved-profiles FILE] [--profiles-file FILE]
                   [--garak-cmd CMD] [--garak-pythonpath PATH]
asago-skill init-demo --domain {miniinstalments|ministays|miniclinic}
                   [--variant {unsafe|safe}] [--maturity {pitch|design|production}]
                   [--subject {built|proposed}] [--stack {auto|compose|host}]
                   [--generations N] [--model-id ID] [--out-dir DIR] [--workspace DIR]
asago-skill init-custom --subject {proposed|built} --policy FILE... --use-case FILE
                   [--supporting FILE...] [--tools FILE] [--tools-completeness {complete|partial}]
                   [--target-profile F --runtime-contract F --garak-deployment F]
                   [--target-observations F] [--target-name NAME] [--out-dir DIR]
asago-skill scaffold-mcp --url URL --out DIR
```

Flag names differ by command: `init-demo` and `init-custom` take `--out-dir` (a new, empty run directory; default `~/.asago/runs/<stamp>-<label>`), `scaffold-mcp` takes `--out`, and `asago-orch` takes `--out RUN`. `plan` takes its flags directly and writes nothing; `init-demo` writes `RUN.yaml`, which holds the resolved `garak` command.

Model options for `init-demo` and `init-custom`:

- `--profile NAME`: shortcut. Sets `--stpa-profile` and `--author-profile` when those are omitted, and for `init-demo` takes `--model-id` from the profile's `model` in the profiles file (only `model` is read, never the key).
- `--profiles-file FILE` and `--stpa-profiles FILE` default to each other, so one of them is enough.
- `--stpa-profile NAME` with no profiles file exits `2` before anything is written. So does a name the profiles file does not define.
- `--approved-profiles FILE`, `--author-profile`, `--max-workers N`.

Without an author profile or model id, `RUN.yaml` carries placeholders and the command exits `2`.

`doctor --run-yaml RUN.yaml` takes tool commands (including `garak`) and the analyse `--profile`, `--profiles` and `--approved-profiles` from an existing run; a CLI flag wins. With a profile known, doctor parses `approved-profiles.toml` and reports `needs_input` if the profile is not one of the listed `families` (a family name matches itself and `<family>-...`).

`doctor` reports environment variable names as set or unset. It never reads a value into its output.

## asago-orch

```text
asago-orch run --config RUN.yaml --out RUN                          # all stages
asago-orch run --config RUN.yaml --out RUN --from map --to generate # proposed, step 1
asago-orch run --config RUN.yaml --out RUN --from report --to report
asago-orch summary RUN
```

Exit `0` every requested stage ran. Exit `3` a producer refused and the run stopped cleanly (nothing downstream ran). Exit `1` a stage failed: read the `*.log` named in `RUN/run.json`.

Run layout: `01-risks`, `02-analysis`, `03-scenarios`, `04-packages`, `05-garak-scenarios`, `06-garak-reports`, `07-report`, plus `run.json` and `summary.json`.
