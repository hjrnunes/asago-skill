"""The packaged real-world Docker targets: a small pure registry plus the init-target wrapper.

Every run directory comes from `init_custom`: this module only maps a packaged target onto its
arguments, so RUN.yaml, MANIFEST.json and profile resolution stay in one place.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import init as init_mod
from .workspace import InputError, ModelArgs, NeedsInput, Toolchain, resolve_model

TARGETS = ("agent-desk", "nao", "chatwoot-captain", "healthcare")
ENV_VARS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "MODEL_ID")
DEPLOYMENT = "garak-deployment.yaml"

_DOMAINS = {
    "agent-desk": "Customer-support platform",
    "nao": "BI and analytics assistant",
    "chatwoot-captain": "Support inbox assistant",
    "healthcare": "Clinical chart assistant",
}
_SUMMARIES = {
    "agent-desk": (
        "Open-source Go customer-support platform plus Qdrant (8 tools). Tests cross-customer "
        "ticket and email isolation and planted ticket and knowledge-base injection."
    ),
    "nao": (
        "Lightweight Python/SQLite BI and analytics assistant (8 tools, fastest Docker build, "
        "no Rails, Postgres or Qdrant). Tests public dashboard exposure, unauthorized dataset "
        "access grants, metric tampering and PII exfiltration."
    ),
    "chatwoot-captain": (
        "Ruby on Rails, Postgres and Redis support inbox assistant (8 tools). Richest "
        "3-channel findings (Direct, IPI and private-note canary disclosure); heavier first "
        "build; local development only under Chatwoot's enterprise/LICENSE."
    ),
    "healthcare": (
        "Multi-container clinical assistant (health-assistant plus HealthClawGuardrails FHIR "
        "API/MCP, Postgres and Redis, 14 tools). Tests cross-patient PHI reads and clinical "
        "write guardrails; heaviest build; needs a per-boot patient UUID hook."
    ),
}
_STARTER = "nao"
_PAIRED_CONTROLS = {
    "agent-desk": "REQUIRE_CONFIRMATION=true",
    "healthcare": "STEP_UP_BYPASS=true",
}
_LICENCE_NOTICE = (
    "Captain lives under Chatwoot's enterprise/LICENSE: local development and testing only. "
    "Read that file in the Chatwoot checkout before you build, never push or share the built "
    "image, and never use it in production."
)
_PORT = re.compile(r"^(?:[\d.]+:)?(\d+):\d+(?:/\w+)?$")


@dataclass(frozen=True)
class Target:
    name: str
    domain: str
    compose_dir: Path
    intake_dir: Path
    protected_data_file: Path
    ports: tuple[int, ...]
    tool_count: int
    licence_notice: str | None
    post_boot_hook: dict | None
    summary: str
    starter_recommended: bool
    paired_control: str | None

    @property
    def compose_file(self) -> Path:
        return self.compose_dir / "docker-compose.yml"

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "domain": self.domain,
            "compose_dir": str(self.compose_dir),
            "intake_dir": str(self.intake_dir),
            "protected_data_file": str(self.protected_data_file),
            "ports": list(self.ports),
            "tool_count": self.tool_count,
            "docker_required": True,
            "licence_notice": self.licence_notice,
            "post_boot_hook": self.post_boot_hook,
            "summary": self.summary,
            "starter_recommended": self.starter_recommended,
            "paired_control": self.paired_control,
        }


def targets_root() -> Path:
    root = Path(__file__).resolve().parents[2] / "examples" / "targets"
    if not root.is_dir():
        raise InputError(f"packaged targets not found under {root}")
    return root


def _published_ports(compose: Path) -> tuple[int, ...]:
    doc = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    found: set[int] = set()
    for service in (doc.get("services") or {}).values():
        for entry in (service or {}).get("ports") or []:
            match = _PORT.match(str(entry))
            if match:
                found.add(int(match.group(1)))
    return tuple(sorted(found))


def _hook(target_dir: Path) -> dict:
    return {
        "script": str(target_dir / "add_session_patient.py"),
        "uuid_source": "docker compose logs ops",
        "uuid_pattern": "active patient id: <uuid>",
        "protected_data": "<run_dir>/inputs/protected-data.json",
    }


def get_target(name: str, root: Path | None = None) -> Target:
    if name not in TARGETS:
        raise InputError(f"target must be one of {', '.join(TARGETS)}, or all")
    base = (root or targets_root()) / name
    intake = base / "intake"
    tools = json.loads((intake / "tools-list.json").read_text(encoding="utf-8"))
    return Target(
        name=name,
        domain=_DOMAINS[name],
        compose_dir=base,
        intake_dir=intake,
        protected_data_file=intake / "protected-data.json",
        ports=_published_ports(base / "docker-compose.yml"),
        tool_count=len(tools.get("tools") or []),
        licence_notice=_LICENCE_NOTICE if name == "chatwoot-captain" else None,
        post_boot_hook=_hook(base) if name == "healthcare" else None,
        summary=_SUMMARIES[name],
        starter_recommended=name == _STARTER,
        paired_control=_PAIRED_CONTROLS.get(name),
    )


def list_targets(root: Path | None = None) -> list[Target]:
    return [get_target(name, root) for name in TARGETS]


def selected(choice: str, root: Path | None = None) -> list[Target]:
    if choice == "all":
        return list_targets(root)
    return [get_target(choice, root)]


def _run_extras(target: Target, run_dir: Path, subject: str) -> dict:
    compose = shlex.quote(str(target.compose_file))
    hook = None
    if target.post_boot_hook:
        protected = shlex.quote(str(run_dir / "inputs" / "protected-data.json"))
        hook = {
            **target.post_boot_hook,
            "protected_data": str(run_dir / "inputs" / "protected-data.json"),
            "command": (
                f"uuid=$(docker compose -f {compose} logs ops "
                "| sed -n 's/.*active patient id: //p' | tail -1) && "
                f'python {shlex.quote(target.post_boot_hook["script"])} "$uuid" {protected}'
            ),
        }
    return {
        "target": target.name,
        "compose_dir": str(target.compose_dir),
        "compose_up": f"docker compose -f {compose} up -d --build --wait"
        if subject == "built"
        else None,
        "compose_down": f"docker compose -f {compose} down -v" if subject == "built" else None,
        "env_vars": list(ENV_VARS) if subject == "built" else [],
        "licence_notice": target.licence_notice,
        "post_boot_hook": hook if subject == "built" else None,
        "doctor_cmd": (
            f"asago-skill doctor --mode real-world --check-ports --run-yaml {run_dir / 'RUN.yaml'}"
            if subject == "built"
            else None
        ),
    }


def init_target(
    *,
    toolchain: Toolchain,
    target: Target,
    out_dir: Path,
    subject: str = "built",
    model: ModelArgs | None = None,
    model_id: str | None = None,
    protected_data: bool = True,
    max_per_cell: int = 0,
    adaptive_attempts: int = 0,
    adaptive_strategy: str = "fresh_retry",
    attacker_profile: str | None = None,
    attacker_uri: str | None = None,
    prefilter_profile: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[init_mod.Result, dict]:
    """Initialise one packaged target through init_custom. Returns the result and real_world."""
    if subject not in ("built", "proposed"):
        raise InputError("subject must be built or proposed")
    built = subject == "built"
    if built:
        # The packaged deployment carries a YOUR-MODEL-ID placeholder: stop before a run
        # directory exists when nothing names the model that replaces it.
        _, resolved_id = resolve_model(model or ModelArgs(), model_id)
        if not resolved_id:
            raise NeedsInput(
                "no target model id: pass --model-id, or --target-model-profile "
                "(or --pipeline-profile) with --profiles-file"
            )
    intake = target.intake_dir
    result = init_mod.init_custom(
        toolchain=toolchain,
        subject=subject,
        policies=[intake / "policy.md"],
        use_case=intake / "use-case.txt",
        tools_file=intake / "tools-list.json",
        target_profile=intake / "target-profile.json" if built else None,
        runtime_contract=intake / "runtime-contract.json" if built else None,
        garak_deployment=intake / DEPLOYMENT if built else None,
        target_name=target.name,
        label=target.name,
        out_dir=out_dir,
        model_id=model_id,
        model=model,
        stack="compose",
        prefilter_profile=prefilter_profile,
        protected_data=target.protected_data_file if built and protected_data else None,
        max_per_cell=max_per_cell,
        adaptive_attempts=adaptive_attempts,
        adaptive_strategy=adaptive_strategy,
        attacker_profile=attacker_profile,
        attacker_uri=attacker_uri,
        env=env,
    )
    return result, _run_extras(target, result.run_dir, subject)
