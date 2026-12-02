"""Install shared MCP connections for Neovim, Codex, Cursor and Claude Code, and the service.

Client configs keep every entry this inventory does not name, and changed files are
backed up beside the original. --prepare-only writes configuration without checking
commands or credentials and without starting the service.
"""

import argparse
import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from common import (
    ROOT,
    Inventory,
    Spec,
    load_env,
    local_url,
    prepare,
    read_inventory,
    require,
    variables,
    write_json,
    write_private,
)

LABEL = "com.patrickdeyoreo.mcp-shared"
CODEX_TABLE = re.compile(r"\[mcp_servers\.([\w-]+)(?:\.[^\]]+)?\]\s*(?:#.*)?")


def service_path(home: Path) -> str:
    """PATH for the service and its backends, covering the usual Homebrew prefixes."""
    dirs = [
        home / ".local/share/homebrew/bin",
        home / ".local/share/homebrew/sbin",
        home / ".local/bin",
        Path("/opt/homebrew/bin"),
        Path("/opt/homebrew/sbin"),
        Path("/home/linuxbrew/.linuxbrew/bin"),
        Path("/home/linuxbrew/.linuxbrew/sbin"),
        home / ".linuxbrew/bin",
        Path("/usr/local/bin"),
        Path("/usr/bin"),
        Path("/bin"),
        Path("/usr/sbin"),
        Path("/sbin"),
    ]
    return ":".join(map(str, dirs))


def preflight(inventory: Inventory, env: Mapping[str, str]) -> None:
    """Fail unless every enabled backend command and credential is available."""
    for spec in inventory.local.values():
        command = prepare(spec, env).command
        if not shutil.which(command, path=env["PATH"]):
            raise ValueError(f"Missing backend command: {command}")
    for spec in inventory.hosted.values():
        require(variables(spec.get("headers", {})), env)


def connections(inventory: Inventory) -> dict[str, Spec]:
    """Client endpoints: the proxy for local backends, hosted URLs with templated headers."""
    endpoints: dict[str, Spec] = {
        name: {"type": "http", "url": local_url(name)} for name in inventory.local
    }
    for name, spec in inventory.hosted.items():
        headers = spec.get("headers", {})
        if variables(spec["url"]):
            raise ValueError(f"Hosted URLs must be literal; put credentials in headers: {name}")
        if not all(isinstance(value, str) and variables(value) for value in headers.values()):
            raise ValueError(f"Hosted headers must use variable placeholders: {name}")
        endpoints[name] = {"type": "http", "url": spec["url"], "headers": headers}
    return endpoints


def codex_toml(endpoints: dict[str, Spec], helpers: dict[str, str]) -> str:
    tables = []
    for name, spec in endpoints.items():
        lines = [f"[mcp_servers.{name}]", f"url = {json.dumps(spec['url'])}"]
        if name in helpers:
            lines.append(f"http_headers_helper = {json.dumps(helpers[name])}")
        tables.append("\n".join(lines) + "\n")
    return "\n".join(tables)


def merge_codex(source: str, generated: str, managed: set[str]) -> str:
    """Replace the managed [mcp_servers.*] tables of a Codex config, keeping everything else."""
    previous = tomllib.loads(source)  # refuse to rewrite a config that does not parse
    kept = []
    skipping = False
    for line in source.splitlines(keepends=True):
        if line.lstrip().startswith("["):
            match = CODEX_TABLE.fullmatch(line.strip())
            skipping = bool(match and match[1] in managed)
        if not skipping:
            kept.append(line)
    rest = "".join(kept).rstrip()
    result = (rest + "\n\n" if rest else "") + generated
    expected = (previous.get("mcp_servers", {}).keys() - managed) | tomllib.loads(generated).get(
        "mcp_servers", {}
    ).keys()
    if tomllib.loads(result).get("mcp_servers", {}).keys() != expected:
        raise ValueError("Codex config defines managed MCP servers in an unsupported form")
    return result


def merge_cursor(config: dict[str, Any], endpoints: dict[str, Spec], managed: set[str]) -> None:
    servers = config.setdefault("mcpServers", {})
    for name in managed:
        servers.pop(name, None)
    for name, spec in endpoints.items():
        servers[name] = {key: value for key, value in spec.items() if key != "type"}


def merge_claude(
    config: dict[str, Any], endpoints: dict[str, Spec], helpers: dict[str, str], managed: set[str]
) -> None:
    servers = config.setdefault("mcpServers", {})
    for name in managed:
        servers.pop(name, None)
    # Local scope overrides user scope, so drop managed names from every project too.
    for project in config.get("projects", {}).values():
        for name in managed:
            project.get("mcpServers", {}).pop(name, None)
    for name, spec in endpoints.items():
        servers[name] = {"type": "http", "url": spec["url"]}
        if name in helpers:
            servers[name]["headersHelper"] = helpers[name]


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.exists() else {}


def replace(path: Path, text: str) -> None:
    """Write text to path, first backing up different existing content beside it."""
    if path.exists():
        if path.read_text() == text:
            return
        backup = path.with_name(f"{path.name}.pre-mcp-{time.time_ns()}")
        shutil.copy2(path, backup)
        backup.chmod(0o600)
    write_private(path, text)


def install_launchd(home: Path, root: Path, state: Path, prepare_only: bool) -> None:
    plist = {
        "Label": LABEL,
        "ProgramArguments": [
            str(root / ".venv/bin/python"),
            str(root / "src/service.py"),
            "--state-dir",
            str(state),
            "--env-file",
            str(home / ".env"),
        ],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ExitTimeOut": 45,
        "WorkingDirectory": str(home),
        "EnvironmentVariables": {"PATH": service_path(home)},
        "StandardOutPath": str(home / "Library/Logs/mcp-shared.out.log"),
        "StandardErrorPath": str(home / "Library/Logs/mcp-shared.err.log"),
        "ProcessType": "Background",
    }
    target = home / "Library/LaunchAgents" / f"{LABEL}.plist"
    (home / "Library/Logs").mkdir(parents=True, exist_ok=True)
    replace(target, plistlib.dumps(plist).decode())
    if prepare_only:
        return
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    # bootout can return before launchd has finished unregistering the job.
    for _ in range(30):
        loaded = subprocess.run(
            ["launchctl", "bootstrap", domain, str(target)], capture_output=True
        )
        if loaded.returncode == 0:
            return
        time.sleep(0.5)
    raise ValueError("launchd bootstrap failed; inspect launchctl and the service logs")


def install_systemd(home: Path, root: Path, prepare_only: bool) -> None:
    def unit_path(path: Path) -> str:
        return f"%h/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)

    # %h is the home directory and %S is $XDG_STATE_HOME.
    command = [
        unit_path(root / ".venv/bin/python"),
        unit_path(root / "src/service.py"),
        "--state-dir",
        "%S/mcp-shared",
        "--env-file",
        "%h/.env",
    ]
    exec_start = " ".join(f'"{arg}"' for arg in command)
    path = service_path(home).replace(str(home), "%h")
    unit = f"""[Unit]
Description=Shared MCP proxy and supervised backends

[Service]
Type=simple
ExecStart={exec_start}
WorkingDirectory=%h
Restart=on-failure
RestartSec=30
KillMode=control-group
TimeoutStopSec=45
Environment="PATH={path}"
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""
    replace(home / ".config/systemd/user/mcp-shared.service", unit)
    if prepare_only:
        return
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "mcp-shared.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", "mcp-shared.service"], check=True)


def install(home: Path, system: str, *, root: Path = ROOT, prepare_only: bool = False) -> None:
    if system not in ("Darwin", "Linux"):
        raise ValueError("Supported service managers: macOS launchd and Linux systemd")
    inventory = read_inventory(root / "servers.json")
    if not prepare_only:
        preflight(inventory, load_env(home / ".env") | {"PATH": service_path(home)})

    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "mcp-shared"
    endpoints = connections(inventory)
    helpers = {
        name: shlex.join(
            [
                str(root / ".venv/bin/python"),
                str(root / "src/resolve.py"),
                "--connections",
                str(state / "connections.json"),
                "--env-file",
                str(home / ".env"),
                "headers",
                name,
            ]
        )
        for name, spec in endpoints.items()
        if spec.get("headers")
    }

    # Compute every merge before replacing any client file.
    codex = home / ".codex/config.toml"
    cursor = home / ".cursor/mcp.json"
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home) / ".claude.json"
    codex_config = merge_codex(
        codex.read_text() if codex.exists() else "",
        codex_toml(endpoints, helpers),
        inventory.names,
    )
    cursor_config = read_json(cursor)
    merge_cursor(cursor_config, endpoints, inventory.names)
    claude_config = read_json(claude)
    merge_claude(claude_config, endpoints, helpers, inventory.names)

    write_json(state / "connections.json", {"mcpServers": endpoints})
    replace(codex, codex_config)
    replace(cursor, json.dumps(cursor_config, indent=2) + "\n")
    replace(claude, json.dumps(claude_config, indent=2) + "\n")
    if system == "Darwin":
        install_launchd(home, root, state, prepare_only)
    else:
        install_systemd(home, root, prepare_only)
    action = "Prepared" if prepare_only else "Installed"
    print(f"{action} {len(endpoints)} MCP connections and the {system} service")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    try:
        install(Path.home(), platform.system(), prepare_only=args.prepare_only)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"MCP setup failed: {error}")


if __name__ == "__main__":
    main()
