"""Run the Genesis CAM MCP server over Streamable HTTP instead of stdio.

Why: a host that spawns MCP servers as sandboxed stdio children (DSH does: the
server runs at Low integrity without SeDebugPrivilege) cannot read the high
integrity get.exe memory, so the current Job/Step is unavailable there. A
server you start yourself keeps your own token, and the host only needs an HTTP
URL.

Usage (start it in a terminal that is elevated if Genesis runs elevated):

    "F:\\PY\\PY\\genesis_MCP\\genesis_mcp\\.venv\\Scripts\\python.exe" serve_http.py
    # host/port via GENESIS_MCP_HTTP_HOST / GENESIS_MCP_HTTP_PORT (default 127.0.0.1:8765)

Then point the host at http://127.0.0.1:8765/mcp (streamable-http).
This file only starts the existing server; it changes no tool behaviour.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import server  # noqa: E402  (path must be prepared first)


def main() -> int:
    host = os.environ.get('GENESIS_MCP_HTTP_HOST', '127.0.0.1')
    port = int(os.environ.get('GENESIS_MCP_HTTP_PORT', '8765'))
    server.mcp.settings.host = host
    server.mcp.settings.port = port
    print(f'Genesis CAM MCP listening on http://{host}:{port}/mcp', flush=True)
    server.mcp.run(transport='streamable-http')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
