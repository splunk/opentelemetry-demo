#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""MCP client that injects W3C trace context into each tool/list request.

The MCP HTTP session is long-lived, so HTTP instrumentors do not create a new
trace per tool call. Putting traceparent/baggage in MCP `_meta` lets the server
restore the agent span as parent of execute_tool spans.

The server may idle-timeout the streamable HTTP session (default 30 minutes
with no in-flight request / GET stream). Reconnect on the next list_tools or
call_tool instead of leaving /prompt 500ing.

The agent opens one MCPClient per /prompt so overlapping Gradio requests do
not share a single SSE GET. Empty Content-Type / "unexpected content type"
from a dead stream is treated as a dead session and retried once.
"""

import asyncio
import logging

from langchain_core.tools import StructuredTool
from mcp import ClientSession
from mcp.client import streamable_http as _streamable_http
from mcp.types import PaginatedRequestParams
from opentelemetry import propagate

_SESSION_STOP_TIMEOUT_S = 5
_SESSION_OPEN_TIMEOUT_S = 30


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
                async with TracedClientSession(read, write) as session:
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


async def load_mcp_tools(client):
    """LangChain tools that call through the traced MCP client (reconnects)."""
    listed = await client.list_tools()
    tools = []
    for mcp_tool in listed.tools:
        async def _run(tool_name=mcp_tool.name, **kwargs):
            result = await client.call_tool(tool_name, kwargs)
            return _tool_result_text(result)

        _run.__name__ = mcp_tool.name
        _run.__doc__ = mcp_tool.description or mcp_tool.name
        tools.append(
            StructuredTool.from_function(
                coroutine=_run,
                name=mcp_tool.name,
                description=mcp_tool.description or mcp_tool.name,
            )
        )
    return tools
