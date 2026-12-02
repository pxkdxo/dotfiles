"""service.py against synthetic probe backends on ephemeral ports; no real credentials."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from common import ROOT, local_url

SECRET = "synthetic-$literal-keep"


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def alive(pid: int) -> bool:
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    stat = result.stdout.strip()
    return result.returncode == 0 and bool(stat) and not stat.startswith("Z")


async def wait_for(predicate, timeout: float = 15, message: str = "condition timed out") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.1)
    raise AssertionError(message)


async def inspect(port: int) -> int:
    """Call the probe through the proxy, check what reached its environment, return its pid."""
    async with (
        streamable_http_client(local_url("probe", port)) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool("inspect_backend", {"marker": "service-test"})
    if result.isError:
        raise AssertionError("probe returned a tool error")
    payload = result.structuredContent
    assert payload is not None, "probe returned no structured content"
    assert payload["marker"] == "service-test"
    assert payload["secret_ok"], "templated secret did not reach the backend"
    assert payload["unrelated_secret_absent"], "uninherited variable reached the backend"
    return payload["pid"]


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="mcp-service-test-")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.port = unused_port()
        self.known_backends: set[int] = set()
        self.process: subprocess.Popen[bytes] | None = None
        self.env = dict(
            os.environ,
            PROBE_PYTHON=sys.executable,
            PROBE_DIR=str(ROOT / "tests"),
            PROBE_SECRET_SOURCE=SECRET,
            UNRELATED_SECRET="must-not-reach-backends",
        )
        self.inventory = self.directory / "servers.json"
        self.write_inventory(
            {
                "command": "${PROBE_PYTHON}",
                "args": ["${PROBE_DIR}/probe_server.py"],
                "env": {"PROBE_SECRET": "${PROBE_SECRET_SOURCE}"},
            }
        )
        self.state = self.directory / "state"
        self.log_path = self.directory / "service.log"
        self.log = self.log_path.open("w")

    def write_inventory(self, probe: dict) -> None:
        self.inventory.write_text(json.dumps({"mcpServers": {"probe": probe}}))

    def start(self, *extra: str) -> subprocess.Popen[bytes]:
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "src/service.py"),
                "--inventory",
                str(self.inventory),
                "--state-dir",
                str(self.state),
                "--port",
                str(self.port),
                "--interval",
                ".5",
                "--timeout",
                "2",
                "--failures",
                "2",
                "--max-restarts",
                "3",
                *extra,
            ],
            env=self.env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        return self.process

    def status(self) -> dict:
        path = self.state / "service.json"
        return json.loads(path.read_text()) if path.exists() else {}

    async def ready(self, process: subprocess.Popen[bytes], previous: int | None = None) -> int:
        """Wait until a running generation serves a probe other than previous; return its pid."""
        deadline = time.monotonic() + 25
        last_error = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f"service exited before readiness (exit {process.returncode})")
            try:
                pid = await asyncio.wait_for(inspect(self.port), 3)
                self.known_backends.add(pid)
                if pid != previous and self.status().get("state") == "running":
                    return pid
            except (Exception, BaseExceptionGroup) as error:
                last_error = type(error).__name__
            await asyncio.sleep(0.15)
        self.fail(f"backend did not become ready; last error={last_error}")

    async def wait_failed(self, timeout: float = 25) -> None:
        await wait_for(
            lambda: self.status().get("state") == "failed",
            timeout=timeout,
            message="service ignored its restart budget",
        )

    async def assert_no_listener(self) -> None:
        async with httpx.AsyncClient(timeout=1) as client:
            try:
                await client.get(f"http://127.0.0.1:{self.port}/status")
            except httpx.HTTPError:
                return
        self.fail("service port still accepts HTTP requests")

    async def asyncTearDown(self):
        if self.process is not None:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            for pid in self.known_backends:
                if alive(pid):
                    os.kill(pid, signal.SIGTERM)
            try:
                await asyncio.to_thread(self.process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                await asyncio.to_thread(self.process.wait)
            for pid in self.known_backends:
                if alive(pid):
                    os.kill(pid, signal.SIGKILL)
        self.log.close()
        for path in self.directory.rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes(), f"secret persisted in {path}")

    async def test_backend_death_recovers_and_sigterm_cleans_children(self):
        process = self.start()
        original = await self.ready(process)
        os.kill(original, signal.SIGKILL)
        replacement = await self.ready(process, previous=original)
        self.assertFalse(alive(original))
        process.send_signal(signal.SIGTERM)
        await wait_for(lambda: process.poll() is not None, message="SIGTERM did not stop service")
        await wait_for(lambda: not alive(replacement), message="backend orphaned after SIGTERM")
        await self.assert_no_listener()

    async def test_missing_variable_fails_before_listening(self):
        self.write_inventory(
            {
                "command": "${PROBE_PYTHON}",
                "args": ["${PROBE_DIR}/probe_server.py"],
                "env": {"PROBE_SECRET": "${UNDEFINED_SECRET}"},
            }
        )
        process = self.start()
        await wait_for(
            lambda: process.poll() is not None,
            timeout=10,
            message="startup with a missing variable did not fail promptly",
        )
        self.assertNotEqual(process.returncode, 0)
        await self.assert_no_listener()
        self.assertIn("UNDEFINED_SECRET", self.log_path.read_text())

    async def test_repeated_backend_failure_exhausts_restart_budget(self):
        process = self.start()
        pid = await self.ready(process)
        for _ in range(3):
            os.kill(pid, signal.SIGKILL)
            pid = await self.ready(process, previous=pid)
        os.kill(pid, signal.SIGKILL)
        await self.wait_failed()
        self.assertTrue(all(not alive(pid) for pid in self.known_backends))
        await self.assert_no_listener()
        self.assertIsNone(
            process.poll(), "service must stay up so a relaunch cannot reset the budget"
        )
        generation = self.status()["generation"]
        await asyncio.sleep(3)
        self.assertEqual(self.status()["generation"], generation)

    async def test_startup_hang_is_bounded_and_child_is_cleaned(self):
        pid_file = self.directory / "hanging.pid"
        code = (
            "import os, time; from pathlib import Path; "
            f"Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(60)"
        )
        self.write_inventory({"command": sys.executable, "args": ["-c", code]})
        self.start("--startup-timeout", "2", "--max-restarts", "0")
        await wait_for(pid_file.exists, timeout=8, message="hanging backend never started")
        pid = int(pid_file.read_text())
        self.known_backends.add(pid)
        await self.wait_failed(timeout=15)
        await wait_for(lambda: not alive(pid), message="startup timeout left the backend running")
        await self.assert_no_listener()


if __name__ == "__main__":
    unittest.main()
