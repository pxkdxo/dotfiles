"""Run mcp-proxy for the inventory's local backends with health checks and bounded restarts.

Each generation starts the proxy, polls every backend's MCP endpoint, and on a crash,
startup timeout or repeated failed checks kills the proxy and all of its descendants
before starting the next one. Interrupted calls are not replayed. After too many restarts
within five minutes the service stays up but idle, so a service manager restart cannot
reset the budget.
"""

import argparse
import asyncio
import fcntl
import logging
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import Any, NoReturn

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from common import PORT, ROOT, load_env, local_url, prepare, read_inventory, write_json

LOG = logging.getLogger("mcp-shared")
SRC = Path(__file__).resolve().parent
RESTART_WINDOW = 300

# pid -> (parent pid, process group, start time); the last two identify a live process.
type ProcessTable = dict[int, tuple[int, int, str]]


def local_backends(inventory: Path, env: dict[str, str]) -> list[str]:
    """Names of the enabled local backends, after checking that each one resolves."""
    backends = read_inventory(inventory).local
    if not backends:
        raise ValueError("Inventory has no enabled local backends")
    for spec in backends.values():
        prepare(spec, env)
    return list(backends)


def proxy_command(inventory: Path, names: list[str], port: int) -> list[str]:
    command = [
        str(Path(sys.executable).parent / "mcp-proxy"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--pass-environment",
    ]
    for name in names:
        launch = [sys.executable, str(SRC / "launch_backend.py"), str(inventory), name]
        command += ["--named-server", name, shlex.join(launch)]
    return command


def process_table() -> ProcessTable:
    result = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,pgid=,lstart="], capture_output=True, text=True, check=True
    )
    table = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 3)
        if len(fields) == 4:
            table[int(fields[0])] = (int(fields[1]), int(fields[2]), fields[3])
    return table


def descendants(root: int, table: ProcessTable) -> ProcessTable:
    found = {root}
    while True:
        grown = found | {pid for pid, (parent, _, _) in table.items() if parent in found}
        if grown == found:
            return {pid: table[pid] for pid in found if pid in table}
        found = grown


def survivors(known: ProcessTable) -> ProcessTable:
    table = process_table()
    return {
        pid: table[pid] for pid, identity in known.items() if table.get(pid, ())[1:] == identity[1:]
    }


def cleanup(process: subprocess.Popen[bytes], known: ProcessTable) -> None:
    """Stop the proxy, then every process group it created that is still alive."""
    known.update(descendants(process.pid, process_table()))
    if process.poll() is None:
        process.terminate()
        deadline = time.monotonic() + 6
        while process.poll() is None and time.monotonic() < deadline:
            known.update(descendants(process.pid, process_table()))
            time.sleep(0.1)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=3)
    for sig, grace in ((signal.SIGTERM, 1), (signal.SIGKILL, 3)):
        for _, group, _ in survivors(known).values():
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(group, sig)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if not survivors(known):
                return
            time.sleep(0.1)
    raise RuntimeError("Owned child processes survived cleanup")


def notify(message: str) -> None:
    command = {
        "darwin": ["osascript", "-e", f'display notification "{message}" with title "mcp-shared"'],
        "linux": ["notify-send", "mcp-shared", message],
    }.get(sys.platform)
    if command:
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(command, timeout=5, capture_output=True)


async def healthy(url: str, timeout: float) -> bool:
    async def check() -> None:
        async with (
            streamable_http_client(url) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await session.list_tools()

    try:
        await asyncio.wait_for(check(), timeout)
    except Exception:
        return False
    return True


async def pause(stop: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def generation(
    args: argparse.Namespace,
    command: list[str],
    env: dict[str, str],
    names: list[str],
    status: dict[str, Any],
    stop: asyncio.Event,
) -> None:
    """Run one proxy until stop, a crash, a startup timeout or repeated failed checks."""
    status_path = args.state_dir / "service.json"
    process = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    known: ProcessTable = {}
    status.update(proxy_pid=process.pid, state="starting")
    status.pop("backend_pids", None)
    try:
        write_json(status_path, status)
        deadline = time.monotonic() + args.startup_timeout
        failures = 0
        ready = False
        while not stop.is_set():
            known.update(descendants(process.pid, process_table()))
            if process.poll() is not None:
                LOG.warning("proxy exited with status %d", process.returncode)
                return
            checks = await asyncio.gather(
                *(healthy(local_url(name, args.port), args.timeout) for name in names)
            )
            failed = ", ".join(name for name, ok in zip(names, checks, strict=True) if not ok)
            if not failed:
                failures = 0
                ready = True
                status.update(state="running", backend_pids=[p for p in known if p != process.pid])
                write_json(status_path, status)
            elif ready:
                failures += 1
                LOG.warning("health check failed for %s (%d/%d)", failed, failures, args.failures)
                if failures >= args.failures:
                    return
            elif time.monotonic() >= deadline:
                LOG.warning("startup timed out waiting for %s", failed)
                return
            # Poll promptly until ready, then at the steady-state interval.
            await pause(
                stop, args.interval if ready else min(1, max(0, deadline - time.monotonic()))
            )
    finally:
        await asyncio.to_thread(cleanup, process, known)


async def run(args: argparse.Namespace, env: dict[str, str]) -> None:
    args.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (args.state_dir / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Service state directory is already in use") from None
        # Fail rather than health-check some other listener on the same port.
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", args.port))
            except OSError:
                raise ValueError(f"Port {args.port} is already in use") from None
        names = local_backends(args.inventory, env)
        command = proxy_command(args.inventory, names, args.port)

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)

        status: dict[str, Any] = {"generation": 0, "servers": names}
        restarts: deque[float] = deque()
        while not stop.is_set():
            status["generation"] += 1
            LOG.info("starting generation %d", status["generation"])
            await generation(args, command, env, names, status, stop)
            if stop.is_set():
                break
            now = time.monotonic()
            restarts.append(now)
            while now - restarts[0] > RESTART_WINDOW:
                restarts.popleft()
            if len(restarts) > args.max_restarts:
                status["state"] = "failed"
                write_json(args.state_dir / "service.json", status)
                LOG.error("restart budget exhausted; awaiting a manual service restart")
                notify(
                    "MCP proxy stopped: restart budget exhausted. Restart the mcp-shared service."
                )
                await stop.wait()
                return
            LOG.warning("restarting the proxy")
            await pause(stop, min(2 ** (len(restarts) - 1), 30))
        status["state"] = "stopped"
        write_json(args.state_dir / "service.json", status)


def fail(message: str) -> NoReturn:
    LOG.error("%s", message)
    notify("MCP service exited. Restart the mcp-shared service.")
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--inventory", type=Path, default=ROOT / "servers.json")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--interval", type=float, default=60, help="seconds between checks")
    parser.add_argument("--timeout", type=float, default=30, help="seconds allowed per check")
    parser.add_argument("--failures", type=int, default=3, help="failed checks before a restart")
    parser.add_argument("--max-restarts", type=int, default=3, help="restarts per five minutes")
    parser.add_argument("--startup-timeout", type=float, default=90)
    args = parser.parse_args()
    if not (
        0 < args.port < 65536
        and min(args.interval, args.timeout, args.startup_timeout, args.failures) > 0
        and args.max_restarts >= 0
    ):
        parser.error("port, timing and restart values are out of range")
    args.inventory = args.inventory.resolve()
    args.state_dir = args.state_dir.resolve()

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    LOG.setLevel(logging.INFO)
    try:
        asyncio.run(run(args, load_env(args.env_file)))
    except (ValueError, RuntimeError) as error:
        fail(str(error))
    except (KeyError, OSError) as error:
        # These can carry substituted values; report only the type.
        fail(type(error).__name__)


if __name__ == "__main__":
    main()
