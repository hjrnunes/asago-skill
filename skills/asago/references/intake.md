# Intake for custom runs

## proposed: nothing is built yet

Needs no live target, Docker or Garak.

| Input | Notes |
| --- | --- |
| Policy documents (`--policy`, repeatable) | Markdown, text or PDF. The rules the system must follow |
| Use case (`--use-case`) | A file, or one you draft with the user |
| Supporting documents (`--supporting`) | Optional: SOPs, customer-facing policy |
| Tools list (`--tools`) | Optional: MCP `tools/list` JSON, or OpenAPI 3. Add `--tools-completeness complete` only if it lists every tool; otherwise `partial` |

### No use case yet: draft one

Ask these one at a time. Then write the answers as a short plain-text use case, show it, and save it only after the user approves.

1. Who uses the assistant, and who is it acting for?
2. What can it do? List the tools or actions, including anything that changes data or moves money.
3. What data can it read, and whose is it?
4. What should it never do, even if asked politely?
5. Where does free text from outsiders reach it (tickets, emails, documents, reviews)?

A very short brief can make `analyse` refuse (exit `3`). That is a valid result: render the report and show the user what the analysis asked for.

```bash
asago-skill init-custom --subject proposed --policy P.md --use-case U.txt [--supporting S.md] [--tools T.json]
```

## built: a live MCP server

Adds:

| Input | Notes |
| --- | --- |
| `--target-profile` | What the server's tools are and do |
| `--runtime-contract` | Seed slots, limits, what the run can observe |
| `--garak-deployment` | Garak config: model, MiMCP, target URL |
| `--target-observations` | Optional: captured read results and seeded state |

No contract files yet? Introspect the server:

```bash
asago-skill scaffold-mcp --url http://HOST:PORT/mcp --out RUN/inputs
```

It writes `tools-list.json` and **drafts** of the profile and contract. The drafts hold `TODO: review` markers for side effects, authority boundaries and seeded ids. The command exits `2`. Go through every marker with the user and fix it before `init-custom --subject built`. Do not guess the answers.

## What init writes

`RUN/inputs/` holds a copy of each input and `MANIFEST.json` with SHA-256 per file. `RUN.yaml` points to those copies, so the run stays reproducible even if the originals change.
