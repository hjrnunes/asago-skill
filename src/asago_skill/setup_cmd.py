"""The three install tiers: exact commands, shared by `doctor` fix strings and `setup`."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .workspace import InputError, repo_root

MINI_AGENTS_URL = "https://github.com/hjrnunes/mini-agents.git"
# Keep in step with the mini-agents pin in pyproject.toml (a test checks it).
MINI_AGENTS_REV = "1a36fcefc0928fe9e0082c6ba13125ae7d0c71a4"
MANAGED_MINI_AGENTS = "~/.local/share/asago/mini-agents"
TIERS = ("light", "stack", "garak", "host")
FULL = ("stack", "garak", "host")

STACK_FIX = "uv sync --extra stack"
GARAK_FIX = "(cd garak-env && uv sync)"


def managed_mini_agents(env: Mapping[str, str], home: Path) -> Path:
    """`$ASAGO_MINI_AGENTS_DIR`, else the managed checkout under the user data directory."""
    if env.get("ASAGO_MINI_AGENTS_DIR"):
        return Path(env["ASAGO_MINI_AGENTS_DIR"]).expanduser()
    return home / ".local" / "share" / "asago" / "mini-agents"


def _gateway_steps(target: str) -> str:
    return (
        f"git -C {target} checkout {MINI_AGENTS_REV} && (cd {target} && "
        "uv sync --frozen --extra gateway && .venv/bin/python scripts/patch_ogx_streaming.py)"
    )


def host_fix(target: str = MANAGED_MINI_AGENTS) -> str:
    """Copy-pasteable (idempotent) setup of the host-stack gateway checkout."""
    return (
        f"{{ [ -d {target}/.git ] || git clone {MINI_AGENTS_URL} {target}; }} "
        f"&& {_gateway_steps(target)}"
    )


def garak_fix(root: Path | None) -> str:
    return f"(cd {shlex.quote(str(root / 'garak-env'))} && uv sync)" if root else GARAK_FIX


def stack_fix(root: Path | None) -> str:
    return f"(cd {shlex.quote(str(root))} && {STACK_FIX})" if root else STACK_FIX


@dataclass
class Step:
    tier: str
    description: str
    argv: list[str]
    cwd: Path | None = None
    skip_reason: str | None = None


def plan_steps(
    tiers: list[str], root: Path | None, target: Path, *, checkout_exists: bool
) -> list[Step]:
    steps: list[Step] = []
    for tier in tiers:
        if tier in ("light", "stack", "garak") and root is None:
            raise InputError(f"the {tier} tier needs an asago-skill checkout; run from one")
        if tier == "light":
            steps.append(Step(tier, "install the helpers only", ["uv", "sync"], root))
        elif tier == "stack":
            steps.append(
                Step(tier, "install the pinned pipeline", ["uv", "sync", "--extra", "stack"], root)
            )
        elif tier == "garak":
            assert root
            steps.append(Step(tier, "install Garak and MiMCP", ["uv", "sync"], root / "garak-env"))
        elif tier == "host":
            steps.append(
                Step(
                    tier,
                    "clone mini-agents",
                    ["git", "clone", MINI_AGENTS_URL, str(target)],
                    skip_reason="already cloned" if checkout_exists else None,
                )
            )
            steps += [
                Step(
                    tier, "pin mini-agents", ["git", "-C", str(target), "checkout", MINI_AGENTS_REV]
                ),
                Step(
                    tier,
                    "install the gateway extra",
                    ["uv", "sync", "--frozen", "--extra", "gateway"],
                    target,
                ),
                Step(
                    tier,
                    "patch OGX streaming",
                    [".venv/bin/python", "scripts/patch_ogx_streaming.py"],
                    target,
                ),
            ]
    return steps


Runner = Callable[[Step], int]


def run_step(step: Step) -> int:
    return subprocess.run(step.argv, cwd=step.cwd, check=False).returncode


def run_setup(
    tiers: list[str],
    *,
    env: Mapping[str, str],
    home: Path,
    dry_run: bool,
    runner: Runner = run_step,
    emit: Callable[[str], None] = print,
) -> dict:
    """Run each tier's steps in order and stop at the first failure. Re-running is safe."""
    target = managed_mini_agents(env, home)
    steps = plan_steps(tiers, repo_root(), target, checkout_exists=(target / ".git").exists())
    results = []
    failed = False
    for number, step in enumerate(steps, 1):
        line = shlex.join(step.argv) + (f"  (in {step.cwd})" if step.cwd else "")
        if step.skip_reason:
            status = "skipped"
        elif dry_run:
            status = "planned"
        elif failed:
            status = "not_run"
        else:
            emit(f"[{number}/{len(steps)}] {step.description}: {line}")
            code = runner(step)
            status = "ok" if code == 0 else "failed"
            failed = code != 0
        if status in ("skipped", "planned"):
            emit(f"[{number}/{len(steps)}] {status}: {step.description}: {line}")
        results.append({"tier": step.tier, "step": step.description, "status": status})
    return {
        "command": "setup",
        "status": "error" if failed else "ok",
        "exit_code": 1 if failed else 0,
        "dry_run": dry_run,
        "mini_agents_dir": str(target) if "host" in tiers else None,
        "steps": results,
    }
