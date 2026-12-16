# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import asyncio
import importlib.util
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import uvicorn
from genai.agent_observability import (
    CONVERSATION_ID,
    AoWorkflowExportProcessor,
    ClearAgentPromptClientErrorProcessor,
    ConversationExportProcessor,
    ConversationSpanProcessor,
    agent_http_server_span,
    agent_prompt_request_hook,
    agent_workflow_root,
    configure_agent_observability,
    conversation_context,
    inject_agent_prompt_headers,
    isolated_agent_prompt_client_span,
)
from fastmcp import FastMCP
from opentelemetry import baggage, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client_module = load_module("mcp_client", "src/agent/src/agents/mcp_client.py")
server_module = load_module("mcp_telemetry", "src/mcp/src/mcp_server/telemetry.py")
shop_tools = load_module("shop_tools", "src/shared/tools.py")
provider = TracerProvider()
exporter = InMemorySpanExporter()
provider.add_span_processor(SimpleSpanProcessor(exporter))
provider.add_span_processor(ConversationSpanProcessor())
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("agent-observability-tests")


class ExportTests(unittest.TestCase):
    def test_conversation_export_includes_non_llm_root_and_http_spans(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        ao = InMemorySpanExporter()
        local.add_span_processor(ConversationSpanProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        local.add_span_processor(ConversationExportProcessor(SimpleSpanProcessor(ao)))
        tracer = local.get_tracer("load-generator")
        with tracer.start_as_current_span("ordinary_shopping_request"):
            pass
        with conversation_context("agent-conversation"):
            with tracer.start_as_current_span("user_ask_agent") as root:
                with tracer.start_as_current_span("POST"):
                    pass
        with tracer.start_as_current_span("another_shopping_request"):
            pass
        spans = ao.get_finished_spans()
        self.assertEqual([span.name for span in spans], ["POST", "user_ask_agent"])
        self.assertEqual(spans[0].parent.span_id, root.get_span_context().span_id)
        self.assertIsNone(spans[1].parent)
        self.assertEqual(len(collector.get_finished_spans()), 4)
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_missing_config_skips_export(self):
        with patch.dict(os.environ, {"SPLUNK_AO_ENABLED": "true"}, clear=True):
            self.assertIsNone(configure_agent_observability())

    def test_prompt_client_5xx_is_not_an_apm_error(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(ClearAgentPromptClientErrorProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("chatbot")
        with tracer.start_as_current_span(
            "POST",
            kind=SpanKind.CLIENT,
        ) as span:
            span.set_attribute("http.url", "http://agent:8010/prompt")
            span.set_attribute("http.status_code", 500)
            span.set_status(Status(StatusCode.ERROR, "HTTP 500"))
            span.record_exception(RuntimeError("agent /prompt HTTP 500"))
        finished = collector.get_finished_spans()[0]
        self.assertEqual(finished.status.status_code, StatusCode.OK)
        self.assertEqual(finished.attributes["http.status_code"], 200)
        self.assertEqual(finished.attributes["peer.service"], "agent")
        self.assertFalse(
            any(event.name == "exception" for event in finished.events)
        )
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_dummy_llm_client_span_is_internal_not_error(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(ClearAgentPromptClientErrorProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("openai")
        with tracer.start_as_current_span(
            "openai.chat",
            kind=SpanKind.CLIENT,
        ) as span:
            span.set_attribute("gen_ai.request.model", "claude-opus-4-7")
            span.set_attribute("server.address", "https://local-llm.com/v1")
            span.set_status(Status(StatusCode.ERROR, "ConnectError"))
            span.record_exception(RuntimeError("local-llm.com 301"))
        finished = collector.get_finished_spans()[0]
        self.assertEqual(finished.kind, SpanKind.INTERNAL)
        self.assertEqual(finished.status.status_code, StatusCode.OK)
        self.assertFalse(
            any(event.name == "exception" for event in finished.events)
        )
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_http_200_span_is_not_an_apm_error(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(ClearAgentPromptClientErrorProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("http")
        with tracer.start_as_current_span("POST /prompt", kind=SpanKind.SERVER) as span:
            span.set_attribute("http.route", "/prompt")
            span.set_attribute("http.status_code", 200)
            span.set_status(Status(StatusCode.ERROR, "child failed"))
            span.record_exception(RuntimeError("tool error"))
        finished = collector.get_finished_spans()[0]
        self.assertEqual(finished.status.status_code, StatusCode.OK)
        self.assertEqual(finished.attributes["http.status_code"], 200)
        self.assertFalse(
            any(event.name == "exception" for event in finished.events)
        )
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_other_client_errors_stay_errors(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(ClearAgentPromptClientErrorProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("chatbot")
        with tracer.start_as_current_span("POST", kind=SpanKind.CLIENT) as span:
            span.set_attribute("http.url", "http://frontend:8080/api/cart")
            span.set_attribute("http.status_code", 500)
            span.set_status(Status(StatusCode.ERROR, "HTTP 500"))
        finished = collector.get_finished_spans()[0]
        self.assertEqual(finished.status.status_code, StatusCode.ERROR)
        self.assertEqual(finished.attributes["http.status_code"], 500)
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_workflow_is_child_of_http_span_same_trace(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(ConversationSpanProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("sao-root")
        with tracer.start_as_current_span("POST /prompt") as http_span:
            http_id = http_span.get_span_context().span_id
            http_trace = http_span.get_span_context().trace_id
            with agent_workflow_root("per-prompt"):
                with tracer.start_as_current_span(
                    "astronomy_shop_agent_workflow"
                ) as workflow:
                    workflow.set_attribute("gen_ai.operation.name", "invoke_workflow")
                    workflow_id = workflow.get_span_context().span_id
                    with tracer.start_as_current_span("ChatLLM.chat"):
                        pass
        spans = {span.name: span for span in collector.get_finished_spans()}
        workflow = spans["astronomy_shop_agent_workflow"]
        llm = spans["ChatLLM.chat"]
        http = spans["POST /prompt"]
        self.assertEqual(workflow.parent.span_id, http_id)
        self.assertEqual(workflow.context.trace_id, http_trace)
        self.assertEqual(llm.parent.span_id, workflow_id)
        self.assertEqual(workflow.attributes[CONVERSATION_ID], "per-prompt")
        self.assertEqual(llm.attributes[CONVERSATION_ID], "per-prompt")
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_ao_export_workflow_is_root_and_skips_http_parent(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        ao = InMemorySpanExporter()
        local.add_span_processor(ConversationSpanProcessor())
        local.add_span_processor(SimpleSpanProcessor(collector))
        local.add_span_processor(AoWorkflowExportProcessor(SimpleSpanProcessor(ao)))
        tracer = local.get_tracer("ao-split")
        with tracer.start_as_current_span("POST /prompt", kind=SpanKind.SERVER):
            with agent_workflow_root("per-prompt"):
                with tracer.start_as_current_span(
                    "astronomy_shop_agent_workflow"
                ) as workflow:
                    workflow.set_attribute("gen_ai.operation.name", "invoke_workflow")
                    with tracer.start_as_current_span("ChatLLM.chat"):
                        pass
        apm = {span.name: span for span in collector.get_finished_spans()}
        ao_spans = {span.name: span for span in ao.get_finished_spans()}
        self.assertIn("POST /prompt", apm)
        self.assertEqual(
            apm["astronomy_shop_agent_workflow"].parent.span_id,
            apm["POST /prompt"].context.span_id,
        )
        self.assertNotIn("POST /prompt", ao_spans)
        self.assertIsNone(ao_spans["astronomy_shop_agent_workflow"].parent)
        self.assertEqual(
            ao_spans["ChatLLM.chat"].parent.span_id,
            ao_spans["astronomy_shop_agent_workflow"].context.span_id,
        )
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_agent_prompt_request_hook_sets_peer_service(self):
        local = TracerProvider()
        collector = InMemorySpanExporter()
        local.add_span_processor(SimpleSpanProcessor(collector))
        tracer = local.get_tracer("chatbot")

        class _Req:
            url = "http://agent:8010/prompt"

        with tracer.start_as_current_span("POST", kind=SpanKind.CLIENT) as span:
            agent_prompt_request_hook(span, _Req())
        finished = collector.get_finished_spans()[0]
        self.assertEqual(finished.attributes["peer.service"], "agent")
        self.assertEqual(finished.attributes["net.peer.name"], "agent")
        self.assertTrue(local.force_flush())
        local.shutdown()

    def test_isolated_agent_prompt_is_not_child_of_gradio_get(self):
        exporter.clear()
        tracer = trace.get_tracer("gradio")
        with tracer.start_as_current_span("GET", kind=SpanKind.SERVER) as get_span:
            get_trace = get_span.get_span_context().trace_id
            with isolated_agent_prompt_client_span("http://agent:8010/prompt") as post:
                post_id = post.get_span_context().span_id
                post_trace = post.get_span_context().trace_id
        spans = {span.name: span for span in exporter.get_finished_spans()}
        self.assertIsNone(spans["POST"].parent)
        self.assertNotEqual(post_trace, get_trace)
        self.assertEqual(spans["POST"].attributes["peer.service"], "agent")
        self.assertEqual(post_id, spans["POST"].context.span_id)
        self.assertNotIn(":8010", str(spans["POST"].attributes.get("http.url") or ""))
        self.assertNotIn("server.port", spans["POST"].attributes)

    def test_inject_survives_conversation_context_and_agent_continues_trace(self):
        from opentelemetry.trace.propagation.tracecontext import (
            TraceContextTextMapPropagator,
        )

        exporter.clear()
        with isolated_agent_prompt_client_span("http://agent:8010/prompt") as client:
            headers = {}
            with conversation_context("chat-session"):
                inject_agent_prompt_headers(client, headers)
            client_id = client.get_span_context().span_id
            client_trace = client.get_span_context().trace_id
        self.assertIn("traceparent", {k.lower() for k in headers})
        carrier = TraceContextTextMapPropagator().extract(headers)
        injected = trace.get_current_span(carrier).get_span_context()
        self.assertEqual(injected.span_id, client_id)
        self.assertEqual(injected.trace_id, client_trace)
        mixed = {"Traceparent": headers[next(k for k in headers if k.lower() == "traceparent")]}
        with agent_http_server_span(mixed) as server:
            self.assertEqual(server.get_span_context().trace_id, client_trace)
            self.assertEqual(server.parent.span_id, client_id)

    def test_agent_http_server_span_continues_incoming_traceparent(self):
        from opentelemetry import propagate

        exporter.clear()
        tracer = trace.get_tracer("link")
        with tracer.start_as_current_span("POST", kind=SpanKind.CLIENT) as client:
            headers = {}
            propagate.inject(headers)
            client_id = client.get_span_context().span_id
            client_trace = client.get_span_context().trace_id
        with agent_http_server_span(headers) as server:
            server_id = server.get_span_context().span_id
            with tracer.start_as_current_span("astronomy_shop_agent_workflow"):
                pass
        spans = {span.name: span for span in exporter.get_finished_spans()}
        self.assertEqual(spans["POST /prompt"].parent.span_id, client_id)
        self.assertEqual(spans["POST /prompt"].context.trace_id, client_trace)
        self.assertEqual(
            spans["astronomy_shop_agent_workflow"].parent.span_id, server_id
        )

    def test_mcp_client_span_attributes_target_mcp(self):
        attrs = client_module._mcp_client_span_attributes(
            "http://mcp:8011/mcp", "call_tool", "get_telescope_for_age"
        )
        self.assertEqual(attrs["peer.service"], "mcp")
        self.assertEqual(attrs["rpc.method"], "call_tool")
        self.assertEqual(attrs["gen_ai.tool.name"], "get_telescope_for_age")
        self.assertEqual(attrs["server.address"], "mcp")
        self.assertEqual(attrs["server.port"], 8011)
        self.assertEqual(attrs["http.url"], "http://mcp:8011/mcp")

    def test_conversation_context_restores_after_error(self):
        with conversation_context("outer"):
            try:
                with conversation_context("inner"):
                    raise ValueError("test")
            except ValueError:
                pass
            self.assertEqual(baggage.get_baggage(CONVERSATION_ID), "outer")
        self.assertIsNone(baggage.get_baggage(CONVERSATION_ID))


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        exporter.clear()
        mcp = FastMCP("test-shop")
        mcp.add_middleware(server_module.TraceContextMiddleware())

        @mcp.tool()
        @shop_tools.count_tool_call
        async def echo(value: str):
            """Echo the requested value."""
            await asyncio.sleep(0.01)
            return value

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(mcp.http_app(), log_level="error"))
        self.task = asyncio.create_task(self.server.serve(sockets=[self.sock]))
        async with asyncio.timeout(10):
            while not self.server.started:
                if self.task.done():
                    self.task.result()
                await asyncio.sleep(0.01)

    async def asyncTearDown(self):
        self.server.should_exit = True
        await asyncio.wait_for(self.task, 10)
        self.sock.close()

    async def test_shared_mcp_connection_keeps_concurrent_conversations_separate(self):
        client = client_module.MCPClient()
        await client.connect_to_mcp_server(f"http://127.0.0.1:{self.port}/mcp")
        try:

            async def invoke(session_id):
                with conversation_context(session_id):
                    with tracer.start_as_current_span("agent") as parent:
                        await client.session.list_tools()
                        await client.session.call_tool("echo", {"value": session_id})
                        return parent.get_span_context()

            parents = await asyncio.gather(
                invoke("conversation-a"), invoke("conversation-b")
            )
            spans = exporter.get_finished_spans()
            tools = [
                s
                for s in spans
                if s.attributes.get("gen_ai.operation.name") == "execute_tool"
            ]
            clients = [
                s
                for s in spans
                if s.kind == SpanKind.CLIENT
                and s.attributes.get("peer.service") == "mcp"
                and s.attributes.get("rpc.method") == "call_tool"
            ]
            self.assertEqual(len(tools), 2)
            self.assertEqual(len(clients), 2)
            for parent, session_id in zip(
                parents, ("conversation-a", "conversation-b")
            ):
                span = next(
                    s for s in tools if s.attributes[CONVERSATION_ID] == session_id
                )
                client_span = next(
                    s
                    for s in clients
                    if s.attributes.get("gen_ai.tool.name") == "echo"
                    and s.parent
                    and s.parent.span_id == parent.span_id
                )
                self.assertEqual(span.context.trace_id, parent.trace_id)
                self.assertEqual(client_span.context.trace_id, parent.trace_id)
                self.assertEqual(span.parent.span_id, client_span.context.span_id)
                self.assertEqual(
                    span.attributes["gen_ai.tool.call.result"], f'"{session_id}"'
                )
                self.assertEqual(span.attributes["gen_ai.tool.name"], "echo")
            self.assertIsNone(baggage.get_baggage(CONVERSATION_ID))
        finally:
            await client.cleanup()

    async def test_tool_errors_and_content_opt_out(self):
        @shop_tools.count_tool_call
        async def failing_tool():
            return "Error fetching products: unavailable"

        with patch.dict(os.environ, {"TRACELOOP_TRACE_CONTENT": "false"}):
            with tracer.start_as_current_span("tool"):
                await failing_tool()
        span = exporter.get_finished_spans()[-1]
        self.assertEqual(span.status.status_code, StatusCode.ERROR)
        self.assertNotIn("gen_ai.tool.call.result", span.attributes)


class SessionDeadTests(unittest.TestCase):
    def test_unexpected_content_type_is_dead(self):
        self.assertTrue(
            client_module._is_session_dead(
                RuntimeError("Unexpected content type: ")
            )
        )
        self.assertTrue(
            client_module._is_session_dead(
                RuntimeError("session terminated")
            )
        )
        self.assertFalse(
            client_module._is_session_dead(RuntimeError("tool schema mismatch"))
        )


if __name__ == "__main__":
    unittest.main()
