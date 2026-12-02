"""Client config and service generation in throwaway homes; never starts a service."""

import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import install
from common import ROOT, Inventory, local_url, read_inventory

SERVERS = {
    "local": {"command": "example"},
    "hosted": {
        "type": "http",
        "url": "https://example.com/mcp",
        "headers": {"Authorization": "Bearer ${TOKEN}"},
    },
    "disabled": {"command": "example", "enabled": False},
}
TEMPLATED = {
    "type": "http",
    "url": "https://example.com/mcp",
    "headers": {"Authorization": "Bearer ${TOKEN}"},
}


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "Different User"
        self.state = self.home / ".local/state"
        environment = patch.dict(
            os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(self.state)}
        )
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def write(self, relative: str, text: str) -> Path:
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def install_twice(self, system: str) -> tuple[Path, list[Path]]:
        """Install over existing client configs twice; return the root and the client files."""
        root = self.home / ".local/etc/mcp-shared"
        self.write(".local/etc/mcp-shared/servers.json", json.dumps({"mcpServers": SERVERS}))
        codex = self.write(
            ".codex/config.toml",
            'model = "test"\n[mcp_servers.extra]\ncommand = "extra"\n'
            '[mcp_servers.local]\nurl = "http://old"\n[mcp_servers.disabled]\nurl = "http://old"\n',
        )
        cursor = self.write(
            ".cursor/mcp.json",
            json.dumps({"other": 42, "mcpServers": {"extra": {}, "disabled": {}}}),
        )
        project = {
            "mcpServers": {"local": {}, "project_extra": {}},
            "hasTrustDialogAccepted": False,
        }
        claude = self.write(
            ".claude.json",
            json.dumps(
                {
                    "keep": "value",
                    "mcpServers": {"extra": {}, "disabled": {}},
                    "projects": {"p": project},
                }
            ),
        )
        clients = [codex, cursor, claude]
        with redirect_stdout(io.StringIO()):
            install.install(self.home, system, root=root, prepare_only=True)
            first = [path.read_bytes() for path in clients]
            install.install(self.home, system, root=root, prepare_only=True)
        self.assertEqual(first, [path.read_bytes() for path in clients])
        return root, clients

    def assert_clients_merged(self, root: Path, clients: list[Path]) -> None:
        codex, cursor, claude = clients
        managed = {"extra", "local", "hosted"}

        codex_config = tomllib.loads(codex.read_text())
        self.assertEqual(codex_config["model"], "test")
        self.assertEqual(codex_config["mcp_servers"].keys(), managed)
        self.assertEqual(codex_config["mcp_servers"]["local"]["url"], local_url("local"))
        self.assertIn("http_headers_helper", codex_config["mcp_servers"]["hosted"])

        cursor_config = json.loads(cursor.read_text())
        self.assertEqual(cursor_config["other"], 42)
        self.assertEqual(cursor_config["mcpServers"].keys(), managed)
        self.assertEqual(cursor_config["mcpServers"]["hosted"]["headers"], TEMPLATED["headers"])

        claude_config = json.loads(claude.read_text())
        self.assertEqual(claude_config["keep"], "value")
        self.assertEqual(claude_config["mcpServers"].keys(), managed)
        self.assertIn("headersHelper", claude_config["mcpServers"]["hosted"])
        self.assertNotIn("headers", claude_config["mcpServers"]["hosted"])
        project = claude_config["projects"]["p"]
        self.assertEqual(project["mcpServers"].keys(), {"project_extra"})
        self.assertFalse(project["hasTrustDialogAccepted"])

        connections = self.state / "mcp-shared/connections.json"
        self.assertEqual(connections.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(connections.read_text())["mcpServers"]["hosted"], TEMPLATED)
        self.assertFalse((root / "connections.json").exists())
        for path in [*clients, connections]:
            self.assertNotIn(str(ROOT), path.read_text())

    def test_launchd_install(self):
        root, clients = self.install_twice("Darwin")
        self.assert_clients_merged(root, clients)
        agent = self.home / "Library/LaunchAgents" / f"{install.LABEL}.plist"
        plist = plistlib.loads(agent.read_bytes())
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(
            plist["ProgramArguments"][:2],
            [str(root / ".venv/bin/python"), str(root / "src/service.py")],
        )

    def test_systemd_install(self):
        root, clients = self.install_twice("Linux")
        self.assert_clients_merged(root, clients)
        unit = (self.home / ".config/systemd/user/mcp-shared.service").read_text()
        self.assertIn('ExecStart="%h/.local/etc/mcp-shared/.venv/bin/python"', unit)
        self.assertIn('"--state-dir" "%S/mcp-shared"', unit)
        self.assertNotIn(str(self.home), unit)

    def test_repository_inventory_generates_every_enabled_server(self):
        inventory = read_inventory(ROOT / "servers.json")
        endpoints = install.connections(inventory)
        self.assertEqual(endpoints.keys(), inventory.local.keys() | inventory.hosted.keys())

    def test_hosted_credentials_must_be_header_variables(self):
        for spec in (
            {"url": "https://example.com/mcp", "headers": {"X-Key": "literal-secret"}},
            {"url": "https://example.com/${TOKEN}/mcp"},
        ):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                install.connections(Inventory({"hosted"}, {}, {"hosted": spec}))

    def test_codex_config_that_cannot_be_merged_is_left_alone(self):
        generated = '[mcp_servers.time]\nurl = "http://localhost"\n'
        for source in ("invalid = [", 'mcp_servers.time.url = "http://old"\n'):
            with self.subTest(source=source), self.assertRaises(ValueError):
                install.merge_codex(source, generated, {"time"})

    def test_resolve_prints_resolved_headers_only_to_stdout(self):
        connections = self.write(
            "connections.json",
            json.dumps(
                {
                    "mcpServers": {
                        "local": {"type": "http", "url": local_url("local")},
                        "hosted": TEMPLATED,
                    }
                }
            ),
        )
        env_file = self.write(".env", "TOKEN=synthetic-secret\n")

        def resolve(*command: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "src/resolve.py"),
                    "--connections",
                    str(connections),
                    "--env-file",
                    str(env_file),
                    *command,
                ],
                capture_output=True,
                text=True,
                env={"PATH": "/usr/bin:/bin"},
            )

        headers = resolve("headers", "hosted")
        self.assertEqual(headers.returncode, 0, headers.stderr)
        self.assertEqual(json.loads(headers.stdout), {"Authorization": "Bearer synthetic-secret"})

        acp = resolve("acp")
        self.assertEqual(acp.returncode, 0, acp.stderr)
        self.assertEqual(
            {server["name"]: server["headers"] for server in json.loads(acp.stdout)},
            {
                "local": [],
                "hosted": [{"name": "Authorization", "value": "Bearer synthetic-secret"}],
            },
        )

        env_file.write_text("TOKEN=\n")
        empty = resolve("headers", "hosted")
        self.assertNotEqual(empty.returncode, 0)
        self.assertEqual(empty.stdout, "")
        self.assertIn("TOKEN", empty.stderr)


if __name__ == "__main__":
    unittest.main()
