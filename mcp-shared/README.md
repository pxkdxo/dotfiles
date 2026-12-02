# Shared MCP

One `mcp-proxy`, supervised by launchd or systemd, runs each local MCP server once and serves
it at `http://127.0.0.1:37373/servers/<name>/mcp`. Neovim, Codex, Cursor and Claude Code all
connect to those endpoints, plus the hosted servers (GitHub, Context7) directly.

`servers.json` is the inventory. Values such as `${GITHUB_PERSONAL_ACCESS_TOKEN}` are
templates, filled from `~/.env` (then the process environment) only in memory, never written
to disk.

## Setup

1. Install `uv`, Node.js/npm and Homebrew.
2. Restore `~/.env` (mode 600) with `ATLASSIAN_API_TOKEN`, `ATLASSIAN_URL`,
   `ATLASSIAN_USERNAME`, `AWS_REGION`, `CONTEXT7_API_KEY` and `GITHUB_PERSONAL_ACCESS_TOKEN`.
   AWS tools also need your AWS profiles.
3. Run `~/.local/etc/setup-mcp.sh`, then restart the clients.

Setup creates `.venv` from `requirements.lock`, checks every backend command and credential,
then:

- writes `$XDG_STATE_HOME/mcp-shared/connections.json` (read by Neovim and the header helper)
- updates `~/.codex/config.toml`, `~/.cursor/mcp.json` and `~/.claude.json`, replacing only
  servers named in the inventory and backing up each changed file beside it
- installs and starts the service

Re-run it after editing `servers.json`. `setup-mcp.sh --prepare-only` writes the same files
without checking credentials or starting the service. Cursor may need new servers enabled.

Codex and Claude Code get hosted-server headers from `src/resolve.py` at connect time, so
GUI launches work without the variables in their environment. A project `.mcp.json` can
still override these user-scope servers in Claude Code.

## Operating

| | macOS | Linux |
|---|---|---|
| Status | `launchctl print gui/$(id -u)/com.patrickdeyoreo.mcp-shared` | `systemctl --user status mcp-shared` |
| Logs | `~/Library/Logs/mcp-shared.err.log` | `journalctl --user -u mcp-shared` |
| Restart | `launchctl kickstart -k gui/$(id -u)/com.patrickdeyoreo.mcp-shared` | `systemctl --user restart mcp-shared` |

`$XDG_STATE_HOME/mcp-shared/service.json` shows the current state (`starting`, `running`,
`failed`, `stopped`) and process ids. The service restarts the proxy when it exits or a
backend keeps failing health checks; interrupted calls are not replayed. After more than
three restarts in five minutes it stops, notifies you, and stays idle until restarted by
hand. Port 37373 must be free.

On Linux the service runs while you are logged in; `loginctl enable-linger "$USER"` keeps it
running after logout.

## Adding a server

Add an entry to `servers.json`:

- local: `command`, optional `args`, `env` and `cwd`. A backend inherits only `PATH`, `HOME`,
  `TMPDIR`, `USER`, `LANG`, `LC_ALL` and the `XDG_*` directories, unless `inherit` lists the
  variables to pass instead.
- hosted: `type: "http"`, a literal `url`, and `headers` whose values contain the credential
  variables.
- `"enabled": false` keeps an entry but removes it from every client.

Names use lowercase letters, digits, `_` and `-`. Then re-run `setup-mcp.sh`.

## Layout

```
servers.json           inventory
src/install.py         setup: client configs, connections.json, service
src/service.py         supervisor for mcp-proxy and its backends
src/launch_backend.py  mcp-proxy's command for each backend
src/resolve.py         resolves hosted headers for clients
src/common.py          inventory, environment and template handling
tests/                 unit tests and a probe backend
```

## Development

```sh
cd ~/.local/etc/mcp-shared
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
ruff format src tests && ruff check src tests
uvx ty check
```

To change dependencies, edit `pyproject.toml`, then run
`uv pip compile pyproject.toml -o requirements.lock --no-header --no-annotate` and re-run
setup.
