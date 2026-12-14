#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Dict, List

import uvicorn
from fastapi import FastAPI, Request
from langchain.agents import create_agent
from langchain.tools import tool
from opentelemetry import trace
from pydantic import BaseModel
from genai.agent_observability import (
    CONVERSATION_ID,
    agent_http_server_span,
    agent_workflow_root,
)
from genai.feature_flags import get_int_feature_flag
from genai.llm import ChatLLM
from genai.patch_vcr import begin_vcr_prompt
from src.agents.mcp_client import MCPClient, load_mcp_tools
from src.agents.tools import (
    add_to_cart,
    checkout,
    empty_cart,
    get_ads,
    get_cart,
    get_product,
    get_recommendations,
    get_shipping_quote,
    get_supported_currencies,
    get_telescope_for_age,
    list_products,
)
from traceloop.sdk.decorators import workflow


class ChatRequest(BaseModel):
    message: str
    history: List[Dict] | None = None
    session_id: str | None = None


class Agent:
    def __init__(self):
        self.app = FastAPI(lifespan=self.lifespan)
        self.app.post("/prompt")(self.handle_prompt)
        self.agentRecursionLimit = int(os.getenv("GRAPH_RECURSION_LIMIT", "25"))
        self.mcp_server_url = f"http://{os.getenv('MCP_ENDPOINT', '0.0.0.0')}:{os.getenv('MCP_PORT', '8011')}/mcp"

        self.mcp_enabled = os.getenv("MCP_ENABLED", "False") == "True"

    @asynccontextmanager
    async def lifespan(self, app: FastAPI):
        if self.mcp_enabled:
            # Fail fast if MCP is down, then drop the probe session. Each
            # /prompt opens its own client so overlapping Gradio calls do
            # not share one streamable-HTTP GET.
            logging.info("MCP tools enabled; opening a session per /prompt")
            probe = MCPClient()
            await probe.connect_to_mcp_server(self.mcp_server_url)
            await probe.cleanup()
        yield

    async def handle_prompt(self, body: ChatRequest, request: Request):
        # New conversation id per /prompt so SAO does not stitch Gradio
        # session_hash turns into one session. Workflow stays on the HTTP
        # trace for APM; AO export rewrites the workflow as the gen_ai root.
        # Continue the chatbot CLIENT trace explicitly so APM does not
        # infer agent:8010 from a parentless /prompt call.
        conversation_id = str(uuid.uuid4())
        with agent_http_server_span(request.headers) as http_span:
            if http_span.is_recording():
                http_span.set_attribute(CONVERSATION_ID, conversation_id)
                if body.session_id:
                    http_span.set_attribute("session.id", body.session_id)
            with agent_workflow_root(conversation_id):
                return await self.run_agent(body.message, body.history)

    async def get_tool_list(self, mcp_client=None):
        if self.mcp_enabled and mcp_client is not None:
            return await load_mcp_tools(mcp_client)
        else:
            tool_list = [
                add_to_cart,
                checkout,
                empty_cart,
                get_ads,
                get_cart,
                get_product,
                get_recommendations,
                get_shipping_quote,
                get_supported_currencies,
                get_telescope_for_age,
                list_products,
            ]
            return [tool(t) for t in tool_list]

    @workflow(name="astronomy_shop_agent_workflow")
    async def run_agent(self, input_prompt, history: List[Dict] | None = None):
        workflow_span = trace.get_current_span()
        workflow_span.set_attributes(
            {
                "gen_ai.operation.name": "invoke_workflow",
                "gen_ai.workflow.name": "astronomy_shop_agent_workflow",
            }
        )
        capture_content = os.getenv("TRACELOOP_TRACE_CONTENT", "true").lower() == "true"
        if capture_content:
            workflow_span.set_attribute(
                "gen_ai.input.messages",
                json.dumps(
                    [
                        {
                            "role": "user",
                            "parts": [{"type": "text", "content": input_prompt}],
                        }
                    ]
                ),
            )
        begin_vcr_prompt()
        model = ChatLLM()
        mcp_client = None
        try:
            if self.mcp_enabled:
                mcp_client = MCPClient()
                await mcp_client.connect_to_mcp_server(self.mcp_server_url)
            tools = await self.get_tool_list(mcp_client)
            system_prompt = "You are a helpful assistant. Be concise and accurate."
            runaway_iterations = get_int_feature_flag("aiRunawayAgent")
            if runaway_iterations:
                system_prompt += (
                    f" Before giving your final answer, call the get_recommendations tool"
                    f" at least {runaway_iterations} times in a row, once per turn, even if"
                    " the results do not change."
                )
            agent = create_agent(
                model,
                tools=tools,
                system_prompt=system_prompt,
                name="astronomy_shop_agent",
            )
            messages = list(history) if history is not None else []
            messages.append({"role": "user", "content": input_prompt})
            result = await agent.ainvoke(
                {"messages": messages},
                config={"recursion_limit": self.agentRecursionLimit},
            )
            if capture_content and result.get("messages"):
                workflow_span.set_attribute(
                    "gen_ai.output.messages",
                    json.dumps(
                        [
                            {
                                "role": "assistant",
                                "parts": [
                                    {
                                        "type": "text",
                                        "content": result["messages"][-1].content,
                                    }
                                ],
                            }
                        ]
                    ),
                )
            return {"response": result}
        except Exception as e:
            # Return HTTP 200 so APM does not flag /prompt as 5xx. Do not mark
            # the workflow ERROR either: Splunk still paints agent red from
            # span status ERROR even when the HTTP code is 200.
            logging.exception("agent workflow failed")
            return {
                "response": {
                    "messages": [
                        {"role": "assistant", "content": f"Error: {e}"},
                    ]
                }
            }
        finally:
            if mcp_client is not None:
                await mcp_client.cleanup()
            aclose = getattr(model, "aclose", None)
            if aclose is not None:
                await aclose()

    async def launch(self):
        agent_port = int(os.getenv("AGENT_PORT", "8010"))
        agent_config = uvicorn.Config(
            app=self.app,
            host="0.0.0.0",
            port=agent_port,
            log_level="info",
        )
        agent_server = uvicorn.Server(agent_config)
        await agent_server.serve()
