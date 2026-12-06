# asago-skill

Agent skills and small helper CLIs for the Asago pipeline: policy documents in, risk-based
Garak tests and an offline report out.

```text
map -> analyse -> generate -> author -> export -> execute -> report
```

This repository holds two sibling skills and the helpers they call. It runs the pipeline
through `asago-orch`; it contains no pipeline logic of its own.

| Skill | Invocation | Use it to |
| --- | --- | --- |
| `skills/asago` | The agent loads it when you ask to run Asago | Try the bundled `mini-agents` demo, or assess your own policies and use case (`proposed` or `built`) |
| `skills/asago-eval` | You invoke it by name | Run blind evaluations and score them against known answers |

`.claude/skills/` links both, so Claude Code finds them when you open this folder.

## Install

Requires Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                    # asago-skill, asago-eval and the dev tools (light)
uv sync --extra stack      # plus the pinned pipeline (heavy: torch, docling)
(cd garak-env && uv sync)  # Garak fork and MiMCP, in their own environment
```

Already have the checkouts side by side (`asago-orch/`, `mini-agents/`, ...)? Skip the
install and pass `--workspace DIR` to every command; the tools then come from each
checkout's own `.venv`.

The pinned revisions, the Garak plugin gap and the approved-profiles file are in
[`skills/asago/references/setup.md`](skills/asago/references/setup.md).

## asago-skill

```bash
asago-skill plan --mode demo --subject built
asago-skill doctor --subject built --check-ports
asago-skill init-demo --domain miniinstalments --variant unsafe --maturity design
asago-skill init-custom --subject proposed --policy policy.md --use-case use-case.txt
asago-skill scaffold-mcp --url http://localhost:9101/mcp --out ./inputs
```

Each command prints readable text and ends with one JSON line (`--json` prints only the
JSON). Exit codes: `0` done, `2` needs your review or input, `3` blocked, `1` unexpected failure.

Every run gets a fresh directory, `~/.asago/runs/<timestamp>-<label>/`, with the inputs
copied under `inputs/` next to a SHA-256 manifest. Secrets stay in environment variables;
reports show variable names only.

**The report is confidential.** `07-report/report.html` embeds unredacted policy text,
adversarial prompts, tool calls and target replies. Review it before sharing it outside
your organisation.

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
```

The tests are offline. They run the real `asago-orch` and `asago-report` against stub stage tools.

## Licence

Apache-2.0, see [LICENSE](LICENSE).
