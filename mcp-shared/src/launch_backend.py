"""Exec one local inventory backend with its templates expanded in memory.

mcp-proxy runs `launch_backend.py INVENTORY NAME` for each named server.
"""

import os
import sys
from pathlib import Path

from common import prepare, read_inventory


def main() -> None:
    _, inventory, name = sys.argv
    backend = prepare(read_inventory(Path(inventory)).local[name], os.environ)
    if backend.cwd:
        os.chdir(backend.cwd)
    os.execvpe(backend.command, [backend.command, *backend.args], backend.env)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError) as error:
        sys.exit(str(error))
    except OSError as error:
        # Commands and paths can contain substituted values, so report only the error type.
        sys.exit(type(error).__name__)
