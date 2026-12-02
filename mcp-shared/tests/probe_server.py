"""Stdio MCP backend for the service tests: reports its pid and what its environment holds."""

import os

from mcp.server.fastmcp import FastMCP

app = FastMCP("probe")


@app.tool()
def inspect_backend(marker: str) -> dict[str, int | str | bool]:
    """Return this process's pid and the marker, and check the environment without echoing it."""
    return {
        "pid": os.getpid(),
        "marker": marker,
        "secret_ok": os.environ.get("PROBE_SECRET") == "synthetic-$literal-keep",
        "unrelated_secret_absent": "UNRELATED_SECRET" not in os.environ,
    }


if __name__ == "__main__":
    app.run(transport="stdio")
