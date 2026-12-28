"""Entrypoint CLI del servidor MCP.

Uso:
  python -m app.mcp.server                 # transporte stdio (Claude Desktop, Cursor, etc.)
  python -m app.mcp.server --http          # HTTP streamable en 0.0.0.0:8765/mcp
"""

from __future__ import annotations

import argparse

from app.container import build_container
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.mcp.server import create_mcp_server

logger = get_logger("mcp.main")


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP LM Dermatológica")
    parser.add_argument("--http", action="store_true", help="Usar transporte HTTP streamable")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    settings: Settings = get_settings()
    configure_logging(settings.log_level, json_logs=settings.node_env == "production")
    container = build_container(settings)
    try:
        import asyncio

        server = create_mcp_server(container)
        if args.http:
            from mcp.server.transport_security import TransportSecuritySettings

            if settings.node_env == "production" and settings.mcp_allowed_host_list:
                security = TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=settings.mcp_allowed_host_list,
                )
            else:
                security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
            asyncio.run(
                server.run_streamable_http_async(
                    host=args.host,
                    port=args.port,
                    streamable_http_path="/mcp",
                    json_response=True,
                    stateless_http=True,
                    transport_security=security,
                )
            )
        else:
            asyncio.run(server.run_stdio_async())
    finally:
        container.close()


if __name__ == "__main__":
    main()
