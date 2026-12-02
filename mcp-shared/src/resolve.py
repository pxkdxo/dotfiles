"""Print generated connections with hosted header templates resolved in memory.

  headers NAME  one server's headers, for the Codex and Claude Code header helpers
  acp           every connection as ACP session mcpServers, for Neovim

Resolved values go only to the calling process's pipe.
"""

import argparse
import json
import sys
from pathlib import Path

from common import Spec, expand, load_env, require, variables


def resolve_headers(spec: Spec, env: dict[str, str]) -> dict[str, str]:
    headers = spec.get("headers", {})
    require(variables(headers), env)
    return expand(headers, env)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--connections", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("headers").add_argument("server")
    commands.add_parser("acp")
    args = parser.parse_args()

    env = load_env(args.env_file)
    connections = json.loads(args.connections.read_text())["mcpServers"]
    if args.command == "headers":
        output = resolve_headers(connections[args.server], env)
        if not output:
            raise ValueError(f"Server has no headers: {args.server}")
    else:
        output = [
            {
                "name": name,
                "type": "http",
                "url": spec["url"],
                "headers": [
                    {"name": key, "value": value}
                    for key, value in resolve_headers(spec, env).items()
                ],
            }
            for name, spec in connections.items()
        ]
    sys.stdout.write(json.dumps(output))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"MCP connection resolution failed: {error}")
