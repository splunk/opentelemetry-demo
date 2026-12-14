#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0


import asyncio
import logging
import os

from dotenv import load_dotenv
from genai.agent_observability import configure_agent_observability
from genai.mcp_instrumentor_compat import (
    alias_mcp_streamablehttp_client,
    rebind_mcp_streamable_http_client,
)
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from src.mcp_server.astronomy_shop_mcp_server import AstronomyShopMcp
from traceloop.sdk import Traceloop
from traceloop.sdk.instruments import Instruments

logging.basicConfig(level=logging.INFO)

load_dotenv()

alias_mcp_streamablehttp_client()

Traceloop.init(
    app_name=os.getenv("OTEL_SERVICE_NAME", "mcp"),
    block_instruments={Instruments.MCP},
)

rebind_mcp_streamable_http_client()
configure_agent_observability()

HTTPXClientInstrumentor().instrument()


async def start_servers():
    """Runs the MCP server."""
    tasks = []
    mcp = AstronomyShopMcp()
    mcp_server_task = asyncio.to_thread(mcp.run)
    tasks.append(mcp_server_task)
    logging.info("Starting MCP server on port %s", mcp.port)

    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(start_servers())
    except KeyboardInterrupt:
        logging.info("Shutting down servers...")
