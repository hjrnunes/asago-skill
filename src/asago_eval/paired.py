"""Paired unsafe/safe execution: plan once (map..export), execute twice on identical scenarios."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from asago_eval import blind_runner as br

SHARED_ITEMS = ("01-risks", "02-analysis", "03-scenarios", "04-packages", "05-garak-scenarios")
SHARED_FILES = ("run.json", "summary.json", "approved-profiles.toml")
StackFactory = Callable[[str, str], AbstractContextManager[Any]]


def with_local_openai_key(extra: dict[str, str] | None) -> dict[str, str]:
    """Env for a local execute run: a placeholder `OPENAI_API_KEY` only when none is set.

    Garak's OpenAIResponses generator aborts without a key, and the local gateway ignores it.
    An existing key, from `extra` or the environment, is never replaced.
    """
    out = dict(extra or {})
    if not out.get("OPENAI_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
        out["OPENAI_API_KEY"] = "unused"
    return out


def validate_shared(path: Path) -> None:
    if not (path / "05-garak-scenarios").is_dir():
        raise ValueError(f"{path} has no 05-garak-scenarios; it is not a finished map..export run")
    if bad := br.blindness_violations(path, {}):
        raise ValueError(f"gold material in shared run: {bad}")


def seed_variant_dir(shared: Path, run_dir: Path) -> None:
    """Copy the shared planning output into a variant directory (a copy, never a link)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    for name in SHARED_ITEMS:
        if (shared / name).is_dir():
            shutil.copytree(shared / name, run_dir / name, dirs_exist_ok=True)
    for name in SHARED_FILES:
        if (shared / name).is_file():
            shutil.copyfile(shared / name, run_dir / name)


def run_paired(
    *,
    dom: str,
    maturity: str,
    out_root: Path,
    tag: str,
    mini: Path,
    ws: Path | None,
    orch: list[str],
    cfg_args: dict[str, Any],
    deployment: dict[str, Any],
    shared_run: Path | None = None,
    stack_factory: StackFactory | None = None,
    compose: bool = False,
    map_env: dict[str, str] | None = None,
    target_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return {"shared": entry|None, "variants": {variant: entry}}; the caller scores them."""
    out: dict[str, Any] = {"shared": None, "variants": {}}
    if shared_run is not None:
        validate_shared(shared_run)
        shared = shared_run
    else:
        shared = out_root / f"{tag}-{dom}-shared"
        cfg = br.build_run_yaml(dom, None, maturity, shared, mini, workspace=ws, **cfg_args)
        br.write_run_dir(shared, cfg, mini, dom, **deployment)
        code = br.run_blind(orch, shared, cfg, stages=("map", "export"), extra=map_env)
        out["shared"] = {
            "run_dir": str(shared),
            "orch_exit": code,
            "orch_exit_code": code,
            "refused": code == 3,
        }
        if code != 0:
            return out
    for var in ("unsafe", "safe"):
        rd = out_root / f"{tag}-{dom}-{var}"
        vcfg = br.build_run_yaml(dom, var, maturity, rd, mini, workspace=ws, **cfg_args)
        br.write_run_dir(rd, vcfg, mini, dom, **deployment)
        seed_variant_dir(shared, rd)
        extra = {"MINI_AGENTS_DOMAIN": dom, "MINI_AGENTS_UNSAFE": "1" if var == "unsafe" else "0"}
        with stack_factory(dom, var) if stack_factory else nullcontext():
            if compose and ws is not None:
                br.launch(br.compose_command(ws), rd, extra={**extra, **(target_env or {})})
            code = br.run_blind(
                orch,
                rd,
                vcfg,
                stages=("execute", "report"),
                extra=with_local_openai_key(extra),
            )
        out["variants"][var] = {
            "run_dir": str(rd),
            "orch_exit": code,
            "orch_exit_code": code,
            "refused": code == 3,
        }
    return out
