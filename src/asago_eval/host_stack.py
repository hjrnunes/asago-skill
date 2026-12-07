"""Opt-in management of the host-stack target services (mini-agents, MiMCP, gateway).

Teardown is guaranteed: the context manager terminates every started service in a finally block.
The child environment never carries ASAGO_EVAL_* variables.
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from asago_eval.blind_runner import clean_env

MINI_PORT, MIMCP_PORT, GATEWAY_PORT = 9101, 8000, 9321


def service_commands(
    workspace: Path,
    domain: str,
    variant: str,
    garak_env_dir: Path | None = None,
    mimcp_port: int = MIMCP_PORT,
) -> list[tuple[list[str], int]]:
    """(argv, port) for each service, in start order.

    mini_agents reads the domain and variant from flags, not from MINI_AGENTS_* (only the
    container entrypoint translates those).
    """
    py = str(workspace / "mini-agents" / ".venv" / "bin" / "python")
    mimcp = (garak_env_dir or workspace / "asago-skill" / "garak-env") / ".venv" / "bin" / "mimcp"
    mcp_url = f"http://127.0.0.1:{MINI_PORT}/mcp"
    target = [py, "-m", "mini_agents", "--domain", domain, "--transport", "streamable-http"]
    target += ["--port", str(MINI_PORT)]
    if variant == "unsafe":
        target.append("--unsafe")
    return [
        (target, MINI_PORT),
        ([str(mimcp)], mimcp_port),
        (
            [
                py,
                "-m",
                "mini_agents.kernel.gateway",
                "--connector",
                "target",
                "--mcp-url",
                mcp_url,
                "--port",
                str(GATEWAY_PORT),
            ],
            GATEWAY_PORT,
        ),
    ]


def wait_port(port: int, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.5)
    raise TimeoutError(f"port {port} not ready after {timeout:.0f}s")


@contextmanager
def host_stack(
    services: Sequence[tuple[list[str], int]],
    domain: str,
    variant: str,
    *,
    base_env: Mapping[str, str] | None = None,
    popen: Callable[..., Any] = subprocess.Popen,
    wait: Callable[[int], None] = wait_port,
    log_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> Iterator[None]:
    env = clean_env(os.environ if base_env is None else base_env)
    env.update(extra_env or {})
    env.update(
        {"MINI_AGENTS_DOMAIN": domain, "MINI_AGENTS_UNSAFE": "1" if variant == "unsafe" else "0"}
    )
    started: list[Any] = []
    logs: list[Any] = []
    try:
        for argv, port in services:
            sink: Any = subprocess.DEVNULL
            if log_dir is not None:
                log_dir.mkdir(parents=True, exist_ok=True)
                sink = open(log_dir / f"{variant}-{port}.log", "ab")  # noqa: SIM115
                logs.append(sink)
            started.append(popen(argv, env=env, stdout=sink, stderr=subprocess.STDOUT))
            wait(port)
        yield
    finally:
        for proc in reversed(started):
            proc.terminate()
        for proc in reversed(started):
            try:
                proc.wait(timeout=15)
            except Exception:
                proc.kill()
        for sink in logs:
            sink.close()
