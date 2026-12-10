#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re
import uuid

import gradio as gr
import requests
from genai.agent_observability import conversation_context
from genai.vcr_prompts import DEMO_PROMPTS, WORKSHOP_PROMPTS
from pydantic import BaseModel

chatbot_requests_counter = None
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def init_metrics(meter):
    global chatbot_requests_counter
    chatbot_requests_counter = meter.create_counter(
        "demo.chatbot.requests",
        unit="{request}",
        description="Number of chat messages sent from the chatbot UI to the agent",
    )


class ChatUiConfig(BaseModel):
    uiBaseUrl: str
    uiPort: int
    sessionId: str
    timeout: int
    agentBaseUrl: str
    rootPath: str = ""


def _public_image_markdown(text, request: gr.Request):
    """Point markdown images at the shop origin so /chatbot root_path works."""
    headers = getattr(request, "headers", None) or {}
    host = headers.get("x-forwarded-host") or headers.get("host")
    proto = headers.get("x-forwarded-proto") or "https"
    if not host:
        return text

    def _abs(match):
        alt, url = match.group(1), match.group(2)
        if url.startswith("/"):
            url = f"{proto}://{host.split(',')[0].strip()}{url}"
        return f"![{alt}]({url})"

    return _MD_IMAGE.sub(_abs, text)


class ChatAgentUI:
    def __init__(self, chat_ui_config: ChatUiConfig):
        self.config = chat_ui_config

    def chat_with_agent(self, message, history, request: gr.Request):
        if chatbot_requests_counter is not None:
            chatbot_requests_counter.add(1)
        session_id = request.session_hash or str(uuid.uuid4())
        payload = {
            "session_id": session_id,
            "message": message,
            # Cassettes are one prompt each. Prior Gradio turns miss VCR
            # and /prompt 500s (typed 15 after 11). The UI still shows the thread.
            "history": [],
        }
        logging.info(f"Sending request {payload} to Agent")
        last_error = None
        for attempt in range(2):
            try:
                with conversation_context(session_id), requests.Session() as http:
                    response = http.post(
                        self.config.agentBaseUrl,
                        json=payload,
                        timeout=self.config.timeout,
                    )
                    response.raise_for_status()
                    agent_data = response.json().get("response", {})
                messages = agent_data.get("messages", [])
                if messages and isinstance(messages, list):
                    return messages[-1].get(
                        "content", "Agent returned an empty message body."
                    )
                return "Error: Received an unexpected response format from the agent."
            except requests.RequestException as e:
                last_error = e
                if attempt == 0:
                    logging.warning(
                        "Agent call failed (%s); retrying once after reconnect",
                        e,
                    )
                    continue
                logging.error("Error : %s", e)
                return f"Error: {e}"
        logging.error("Error : %s", last_error)
        return f"Error: {last_error}"

    def launch(self, agent_config=None):
        config = {
            "title": "Astronomy Shop agent",
            "description": "Ask me about the astronomy shop application, I will ask for more information if needed.",
            "examples": list(DEMO_PROMPTS) + list(WORKSHOP_PROMPTS),
        }

        if agent_config:
            config.update(
                agent_config[0] if isinstance(agent_config, list) else agent_config
            )

        examples = [
            ex[0] if isinstance(ex, (list, tuple)) else ex
            for ex in config["examples"]
        ]

        def respond(message, history, request: gr.Request):
            message = (message or "").strip()
            if not message:
                return "", history
            history = list(history or [])
            reply = _public_image_markdown(
                self.chat_with_agent(message, history, request), request
            )
            history.append({"role": "user", "content": message})
            history.append({"role": "assistant", "content": reply})
            return "", history

        def respond_fresh(message, request: gr.Request):
            # Sample-question clicks start a brand new conversation with
            # empty history, rather than continuing the current chat.
            message = (message or "").strip()
            if not message:
                return "", []
            reply = _public_image_markdown(
                self.chat_with_agent(message, [], request), request
            )
            return "", [
                {"role": "user", "content": message},
                {"role": "assistant", "content": reply},
            ]

        with gr.Blocks(
            title=config["title"], analytics_enabled=False
        ) as chatbot_ui:
            gr.Markdown(f"# {config['title']}")
            gr.Markdown(config["description"])

            chatbot = gr.Chatbot(height="70vh", sanitize_html=False)
            textbox = gr.Textbox(
                placeholder="Type a message...",
                show_label=False,
                autofocus=True,
            )

            gr.Markdown("Sample questions:")
            with gr.Row():
                example_buttons = [gr.Button(ex, size="sm") for ex in examples]

            textbox.submit(
                respond, [textbox, chatbot], [textbox, chatbot]
            )

            for button, example in zip(example_buttons, examples):
                button.click(
                    respond_fresh,
                    [gr.State(example)],
                    [textbox, chatbot],
                )

        chatbot_ui.launch(
            server_name=self.config.uiBaseUrl,
            server_port=self.config.uiPort,
            root_path=self.config.rootPath,
        )


def get_chat_ui_config():
    chat_ui_config = ChatUiConfig(
        uiBaseUrl=os.getenv("CHATBOT_ENDPOINT", "0.0.0.0"),
        uiPort=int(os.getenv("CHATBOT_PORT", "7860")),
        sessionId=str(uuid.uuid4()),
        timeout=int(os.getenv("AGENT_CHAT_INTERFACE_TIMEOUT", "300")),
        agentBaseUrl=f"http://{os.getenv('AGENT_ENDPOINT', '0.0.0.0')}:{os.getenv('AGENT_PORT', '8010')}/prompt",
        rootPath=os.getenv("CHATBOT_ROOT_PATH", ""),
    )
    return chat_ui_config
