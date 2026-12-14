#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0


import asyncio
import logging
import os

from dotenv import load_dotenv
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.openai import OpenAIInstrumentor
from genai.agent_observability import configure_agent_observability
from genai.feature_flags import init_feature_flags
from genai.mcp_instrumentor_compat import (
    alias_mcp_streamablehttp_client,
    rebind_mcp_streamable_http_client,
)
from src.agents.agents import Agent
from traceloop.sdk import Traceloop
from traceloop.sdk.instruments import Instruments

logging.basicConfig(level=logging.INFO)

load_dotenv()

alias_mcp_streamablehttp_client()

Traceloop.init(
    app_name=os.getenv("OTEL_SERVICE_NAME", "agent"),
    # Built-in MCP instrumentor raises on streamable HTTP
    # (ContextReceiveStream has no _tracer) and paints agent red.
    block_instruments={Instruments.MCP},
)

rebind_mcp_streamable_http_client()
configure_agent_observability()

init_feature_flags()

HTTPXClientInstrumentor().instrument(
    excluded_urls="local-llm.com,vcr.local,localhost,127.0.0.1"
)

if not OpenAIInstrumentor().is_instrumented_by_opentelemetry:
    OpenAIInstrumentor().instrument()


async def start_servers():
    """Run the LangGraph Agent server"""
    tasks = []
    agent = Agent()
    FastAPIInstrumentor.instrument_app(agent.app)
    tasks.append(agent.launch())
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(start_servers())
    except KeyboardInterrupt:
        logging.info("Shutting down servers...")
