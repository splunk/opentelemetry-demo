#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""MCP client that injects W3C trace context into each tool/list request.

The MCP HTTP session is long-lived, so HTTP instrumentors do not create a new
trace per tool call. Each call_tool/list_tools is wrapped in a CLIENT span
with peer.service=mcp so APM can draw agent → mcp. Putting traceparent/baggage
in MCP `_meta` lets the server restore that CLIENT span as parent of
execute_tool spans.

The server may idle-timeout the streamable HTTP session (default 30 minutes
with no in-flight request / GET stream). Reconnect on the next list_tools or
call_tool instead of leaving /prompt 500ing.

The agent opens one MCPClient per /prompt so overlapping Gradio requests do
not share a single SSE GET. Empty Content-Type / "unexpected content type"
from a dead stream is treated as a dead session and retried once.
"""

import asyncio
import logging
from typing import Any
from urllib.parse import urlparse

from langchain_core.tools import StructuredTool
from mcp import ClientSession
from mcp.client import streamable_http as _streamable_http
from mcp.types import PaginatedRequestParams
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind
from pydantic import BaseModel, Field, create_model

_tracer = trace.get_tracer("astronomy-shop.mcp.client")

_SESSION_STOP_TIMEOUT_S = 5
_SESSION_OPEN_TIMEOUT_S = 30


def _mcp_client_span_attributes(url, method, tool_name=None):
    attrs = {"peer.service": "mcp", "rpc.system": "mcp", "rpc.method": method}
    parsed = urlparse(url or "")
    if parsed.hostname:
        attrs["server.address"] = parsed.hostname
        attrs["net.peer.name"] = parsed.hostname
    if parsed.port:
        attrs["server.port"] = parsed.port
        attrs["net.peer.port"] = parsed.port
    if url:
        attrs["http.url"] = url
        attrs["url.full"] = url
    if tool_name:
        attrs["rpc.service"] = tool_name
        attrs["gen_ai.tool.name"] = tool_name
    return attrs


def _trace_metadata(meta=None):
    if meta is None:
        carrier = {}
    elif isinstance(meta, dict):
        carrier = dict(meta)
    else:
        carrier = dict(meta.model_dump(exclude_none=True))
    propagate.inject(carrier)
    return carrier


def _is_session_dead(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name in {
        "MCPError",
        "ClosedResourceError",
        "BrokenResourceError",
        "EndOfStream",
        "ClosedResource",
    }:
        return True
    msg = str(exc).lower()
    return any(
        s in msg
        for s in (
            "connection closed",
            "closed resource",
            "not connected",
            "session terminated",
            "session not found",
            "unexpected content type",
            "content-type",
            "content type",
        )
    )


class TracedClientSession(ClientSession):
    def __init__(self, *args, server_url=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._server_url = server_url or ""

    async def call_tool(
        self,
        name,
        arguments=None,
        read_timeout_seconds=None,
        progress_callback=None,
        *,
        meta=None,
        **kwargs,
    ):
        attrs = _mcp_client_span_attributes(self._server_url, "call_tool", name)
        with _tracer.start_as_current_span(
            f"mcp.call_tool {name}",
            kind=SpanKind.CLIENT,
            attributes=attrs,
        ):
            return await super().call_tool(
                name,
                arguments,
                read_timeout_seconds,
                progress_callback,
                meta=_trace_metadata(meta),
                **kwargs,
            )

    async def list_tools(self, *, params=None):
        params = (
            params.model_copy() if params is not None else PaginatedRequestParams()
        )
        attrs = _mcp_client_span_attributes(self._server_url, "list_tools")
        with _tracer.start_as_current_span(
            "mcp.list_tools",
            kind=SpanKind.CLIENT,
            attributes=attrs,
        ):
            params.meta = _trace_metadata(params.meta)
            return await super().list_tools(params=params)


class MCPClient:
    """One streamable-HTTP session, opened and closed on the same asyncio task.

    AsyncExitStack.aclose() from FastAPI lifespan / a request handler hits
    anyio's 'cancel scope in a different task' and leaks the SSE GET + MCP
    session. A dedicated runner task exits the context managers itself so
    httpx connections, the GET stream, and DELETE /mcp all run.
    """

    def __init__(self):
        self.session = None
        self.url = None
        self._lock = asyncio.Lock()
        self._runner_task = None
        self._ready = None
        self._stop = None
        self._open_error = None

    async def connect_to_mcp_server(self, url):
        self.url = url
        async with self._lock:
            await self._open_session()

    async def _run_session(self):
        self._open_error = None
        try:
            async with _streamable_http.streamable_http_client(url=self.url) as streams:
                read, write = streams[0], streams[1]
                async with TracedClientSession(
                    read, write, server_url=self.url
                ) as session:
                    await session.initialize()
                    self.session = session
                    logging.info("MCP session connected to %s", self.url)
                    self._ready.set()
                    await self._stop.wait()
        except asyncio.CancelledError:
            self._ready.set()
            raise
        except Exception as e:
            self._open_error = e
            logging.warning("MCP session runner failed: %s", e)
            self._ready.set()
        finally:
            self.session = None
            logging.info("MCP session closed for %s", self.url)

    async def _close_session(self):
        task = self._runner_task
        self._runner_task = None
        self.session = None
        if self._stop is not None:
            self._stop.set()
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=_SESSION_STOP_TIMEOUT_S)
            except asyncio.TimeoutError:
                logging.warning("MCP session stop timed out; cancelling")
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception) as e:
                    logging.warning("Error after cancelling MCP session: %s", e)
            except Exception as e:
                logging.warning("Error closing MCP session: %s", e)
        self._ready = None
        self._stop = None

    async def _open_session(self):
        await self._close_session()
        if not self.url:
            raise RuntimeError("MCP server URL is not set")
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._runner_task = asyncio.create_task(
            self._run_session(), name="mcp-session"
        )
        try:
            await asyncio.wait_for(
                self._ready.wait(), timeout=_SESSION_OPEN_TIMEOUT_S
            )
        except asyncio.TimeoutError:
            await self._close_session()
            raise RuntimeError("MCP session initialize timed out") from None
        if self.session is None:
            err = self._open_error
            await self._close_session()
            raise RuntimeError(f"MCP session failed to open: {err}") from err

    async def reconnect(self):
        logging.warning("Reconnecting MCP session to %s", self.url)
        async with self._lock:
            await self._open_session()

    async def _with_session(self, op):
        last = None
        for attempt in range(2):
            async with self._lock:
                if self.session is None:
                    await self._open_session()
                session = self.session
            try:
                return await op(session)
            except Exception as e:
                last = e
                if attempt == 0 and _is_session_dead(e):
                    logging.warning("MCP session failed (%s); reconnecting", e)
                    await self.reconnect()
                    continue
                raise
        raise last

    async def list_tools(self):
        return await self._with_session(lambda session: session.list_tools())

    async def call_tool(self, name, arguments=None):
        return await self._with_session(
            lambda session: session.call_tool(name, arguments)
        )

    async def cleanup(self):
        async with self._lock:
            await self._close_session()


def _tool_result_text(result):
    if getattr(result, "isError", False):
        return str(result)
    texts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts) if texts else str(result)


_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _args_schema_from_mcp(name: str, input_schema) -> type[BaseModel]:
    """Build a Pydantic args schema from an MCP tool's JSON Schema.

    StructuredTool.from_function infers from the Python callable. Our wrapper
    is ``async def _run(**kwargs)``, which drops required fields such as
    get_ads.category and can expose a stray tool_name. Forward inputSchema
    so the LLM, VCR cassette, and FastMCP all agree.
    """
    if hasattr(input_schema, "model_dump"):
        input_schema = input_schema.model_dump(exclude_none=True)
    if not isinstance(input_schema, dict):
        input_schema = {}
    properties = input_schema.get("properties") or {}
    required = set(input_schema.get("required") or [])
    fields: dict[str, Any] = {}
    for key, prop in properties.items():
        if not isinstance(prop, dict):
            prop = {}
        json_type = prop.get("type")
        if isinstance(json_type, list):
            json_type = next((t for t in json_type if t != "null"), "string")
        py_type = _JSON_TYPES.get(json_type, Any)
        desc = prop.get("description")
        if key in required:
            fields[key] = (py_type, Field(..., description=desc))
        else:
            fields[key] = (
                py_type,
                Field(prop.get("default", None), description=desc),
            )
    model_name = "".join(part.title() for part in name.split("_")) + "Input"
    return create_model(model_name, **fields)


def _langchain_tool_from_mcp(client, mcp_tool):
    name = mcp_tool.name
    description = mcp_tool.description or name
    input_schema = getattr(mcp_tool, "inputSchema", None)
    if input_schema is None:
        input_schema = getattr(mcp_tool, "input_schema", None)

    async def _run(**kwargs):
        result = await client.call_tool(name, kwargs)
        return _tool_result_text(result)

    _run.__name__ = name
    _run.__doc__ = description
    return StructuredTool.from_function(
        coroutine=_run,
        name=name,
        description=description,
        args_schema=_args_schema_from_mcp(name, input_schema),
    )


async def load_mcp_tools(client):
    """LangChain tools that call through the traced MCP client (reconnects)."""
    listed = await client.list_tools()
    return [_langchain_tool_from_mcp(client, mcp_tool) for mcp_tool in listed.tools]
