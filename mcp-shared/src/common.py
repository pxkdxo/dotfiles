"""Inventory, environment and template handling shared by the mcp-shared scripts."""

import json
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from string import Template
from typing import Any, NamedTuple

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
PORT = 37373
BASE_ENV = (
    "PATH",
    "HOME",
    "TMPDIR",
    "USER",
    "LANG",
    "LC_ALL",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
)
NAME = re.compile(r"[a-z][a-z0-9_-]*")

type Spec = dict[str, Any]


class Inventory(NamedTuple):
    names: set[str]
    """Every entry, enabled or not."""
    local: dict[str, Spec]
    """Enabled stdio backends that the proxy runs."""
    hosted: dict[str, Spec]
    """Enabled remote HTTP endpoints."""


class Backend(NamedTuple):
    command: str
    args: list[str]
    env: dict[str, str]
    cwd: str | None


def read_inventory(path: Path) -> Inventory:
    entries = json.loads(path.read_text()).get("mcpServers")
    if not isinstance(entries, dict):
        raise ValueError("Inventory requires an mcpServers object")
    inventory = Inventory(set(), {}, {})
    for name, spec in entries.items():
        if not NAME.fullmatch(name):
            raise ValueError(f"Server names must use lowercase letters, digits, _ or -: {name}")
        if not isinstance(spec, dict):
            raise ValueError(f"Server entry must be an object: {name}")
        inventory.names.add(name)
        if spec.get("enabled", True):
            (inventory.hosted if "url" in spec else inventory.local)[name] = spec
    return inventory


def local_url(name: str, port: int = PORT) -> str:
    return f"http://127.0.0.1:{port}/servers/{name}/mcp"


def load_env(env_file: Path | None) -> dict[str, str]:
    """Variables from a dotenv file, read without interpolation, overridden by the process env."""
    values: dict[str, str] = {}
    if env_file is not None:
        if not env_file.is_file():
            raise ValueError(f"Environment file is missing: {env_file}")
        values = {
            key: value
            for key, value in dotenv_values(env_file, interpolate=False).items()
            if value is not None
        }
    return values | dict(os.environ)


def variables(value: Any) -> set[str]:
    """Names referenced by $NAME and ${NAME} templates anywhere in value."""
    if isinstance(value, str):
        return set(Template(value).get_identifiers())
    if isinstance(value, list):
        return set().union(*map(variables, value))
    if isinstance(value, dict):
        return set().union(*map(variables, value.values()))
    return set()


def require(names: Iterable[str], env: Mapping[str, str]) -> None:
    """Raise unless every named variable is set and non-empty."""
    missing = sorted(name for name in names if not env.get(name))
    if missing:
        raise ValueError("Missing or empty environment variables: " + ", ".join(missing))


def expand(value: Any, env: Mapping[str, str]) -> Any:
    """Substitute $NAME and ${NAME} templates in value, recursively, without shell semantics.

    Errors name the variables involved, never their values.
    """
    if isinstance(value, str):
        template = Template(value)
        if not template.is_valid():
            raise ValueError("Invalid variable template")
        missing = sorted(name for name in template.get_identifiers() if name not in env)
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))
        return template.substitute(env)
    if isinstance(value, list):
        return [expand(item, env) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, env) for key, item in value.items()}
    return value


def prepare(spec: Spec, env: Mapping[str, str]) -> Backend:
    """Resolve a local backend entry against env.

    The child environment holds only the entry's `inherit` names (default BASE_ENV) and its
    own `env`, whose variable-backed values must be non-empty.
    """
    require(variables(spec.get("env", {})), env)
    command = expand(spec.get("command"), env)
    args = expand(spec.get("args", []), env)
    values = expand(spec.get("env", {}), env)
    cwd = expand(spec.get("cwd"), env)
    if not isinstance(command, str) or not command:
        raise ValueError("Server command is required")
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("Server arguments must be strings")
    if not isinstance(values, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in values.items()
    ):
        raise ValueError("Server env must map names to strings")
    inherited = {name: env[name] for name in spec.get("inherit", BASE_ENV) if name in env}
    return Backend(command, args, inherited | values, cwd)


def write_private(path: Path, text: str) -> None:
    """Atomically replace path with text, readable only by its owner."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(text)
    os.replace(temp, path)


def write_json(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=2) + "\n")
