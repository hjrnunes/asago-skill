"""Deterministic plan text for the four (mode, subject) journeys."""

from __future__ import annotations

MODES = ("demo", "custom", "real-world")
SUBJECTS = ("built", "proposed")

_STAGES = {
    "map": "map: match the policy documents to AI risks "
    "(local defaults: all-mpnet-base-v2 embeddings, "
    "cross-encoder/ms-marco-MiniLM-L-12-v2 reranker)",
    "analyse": "analyse: STPA-Sec analysis of the use case (can refuse a thin brief)",
    "generate": "generate: turn the analysis into realised test scenarios",
    "author": "author: build a testable artifact package per scenario",
    "export": "export: convert accepted packages into Garak scenarios",
    "execute": "execute: run Garak against the live target",
    "report": "report: render 07-report/report.html and report.md",
}

_RULES = (
    "Run every stage through asago-orch. Never invent risks, analyses, scenarios, packages "
    "or verdicts.",
    "Keep states distinct: a risk match is not a finding, a scenario is not a package, "
    "an exported probe is not a vulnerability, and inconclusive is not a pass.",
    "Every assessment gets a fresh run directory outside the repository. API keys stay in "
    "environment variables and never appear in files, logs or chat.",
    "A refused analyse (asago-orch exit 3) is a result, not a crash: render the report and "
    "explain the blockers.",
    "report.html embeds unredacted policy text, adversarial prompts, tool calls and target "
    "replies. Review it before you share it outside your organisation.",
)

_TITLES = {
    ("demo", "built"): "Demo: run the bundled mini-agents target end to end",
    ("demo", "proposed"): "Demo: design-time analysis of a bundled mini-agents use case",
    ("custom", "built"): "Custom: assess your own live MCP target end to end",
    ("custom", "proposed"): "Custom: design-time threat model of a system you have not built",
    ("real-world", "built"): "Real-world: assess a packaged Docker target end to end",
    (
        "real-world",
        "proposed",
    ): "Real-world: design-time threat model of a packaged target (no Docker)",
}

_INPUTS = {
    ("demo", "built"): [
        "Domain (miniinstalments, ministays or miniclinic), variant (unsafe or safe) and "
        "use-case maturity (pitch, design or production).",
        "A running target stack (docker compose, or the host stack on a machine without Docker).",
    ],
    ("demo", "proposed"): [
        "Domain and use-case maturity. The target stack is not needed.",
    ],
    ("custom", "built"): [
        "One or more policy documents and a use-case description.",
        "target-profile.json, runtime-contract.json and garak-deployment.yaml "
        "(asago-skill scaffold-mcp drafts the first two from a live MCP endpoint).",
        "Optional: tools-list.json, target-observations.json, supporting documents.",
    ],
    ("custom", "proposed"): [
        "One or more policy documents and a use-case description "
        "(drafted with you from a few questions if you have none).",
        "Optional: tools-list.json with its completeness, supporting documents.",
        "No live target, Docker or Garak is used.",
    ],
    ("real-world", "built"): [
        "One target (agent-desk, nao, chatwoot-captain or healthcare) or all four, one at a time.",
        "Docker with Compose v2, and OPENAI_API_KEY, OPENAI_BASE_URL and MODEL_ID in the "
        "environment (never printed).",
        "chatwoot-captain: your confirmation of Chatwoot's enterprise/LICENSE (local development "
        "and testing only).",
    ],
    ("real-world", "proposed"): [
        "One packaged target or all four. The sealed intake files are used: no Docker, "
        "no target stack, no Garak.",
    ],
}

_CHOICES = {
    ("demo", "built"): ["1. doctor", "2. init-demo", "3. start the stack", "4. asago-orch run"],
    ("demo", "proposed"): [
        "1. doctor --subject proposed",
        "2. init-demo --subject proposed",
        "3. asago-orch run --from map --to generate",
        "4. asago-orch run --from report --to report",
    ],
    ("custom", "built"): [
        "1. doctor",
        "2. scaffold-mcp (if the contracts are not written yet) and review the drafts",
        "3. init-custom --subject built",
        "4. start or confirm the target stack",
        "5. asago-orch run",
    ],
    ("custom", "proposed"): [
        "1. doctor --subject proposed",
        "2. init-custom --subject proposed",
        "3. asago-orch run --from map --to generate",
        "4. asago-orch run --from report --to report",
    ],
    ("real-world", "built"): [
        "1. docker compose up -d --build --wait (the target's stack)",
        "2. init-target --target <name|all>",
        "3. healthcare only: add the booted patient UUID (add_session_patient.py)",
        "4. doctor --mode real-world --check-ports --run-yaml RUN.yaml",
        "5. asago-orch run",
        "6. docker compose down -v (with 'all': one stack at a time, down before the next up)",
    ],
    ("real-world", "proposed"): [
        "1. doctor --mode real-world --subject proposed",
        "2. init-target --target <name|all> --subject proposed",
        "3. asago-orch run --from map --to generate",
        "4. asago-orch run --from report --to report",
    ],
}


def stages_for(subject: str) -> list[str]:
    names = ("map", "analyse", "generate", "report") if subject == "proposed" else tuple(_STAGES)
    return [_STAGES[n] for n in names]


def render_plan(mode: str, subject: str) -> str:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if subject not in SUBJECTS:
        raise ValueError(f"subject must be one of {SUBJECTS}, got {subject!r}")
    key = (mode, subject)
    lines = [f"ASAGO PLAN ({mode} / {subject})", _TITLES[key], "", "What I need from you"]
    lines += [f"  - {item}" for item in _INPUTS[key]]
    lines += ["", "Steps"]
    lines += [f"  {item}" for item in _CHOICES[key]]
    lines += ["", "Pipeline stages"]
    for text in stages_for(subject):
        lines.append(f"  [ ] {text}")
    if subject == "proposed":
        lines.append("  [-] author, export and execute are not attempted: nothing is built yet")
    lines += ["", "Ground rules"]
    lines += [f"  {i}. {rule}" for i, rule in enumerate(_RULES, 1)]
    return "\n".join(lines) + "\n"
