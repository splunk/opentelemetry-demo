# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Optional Splunk Agent Observability export alongside the existing collector.

Ported from timhard-splunk/opentelemetry-demo feat/splunk-agent-observability
(0318166a). Collector/APM export stays; SAO is an extra span processor.
"""

import logging
import os
from contextlib import contextmanager

from opentelemetry import baggage, context, propagate, trace
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

CONVERSATION_ID = "gen_ai.conversation.id"


def _agent_prompt_client_span(span) -> bool:
    if span.kind != SpanKind.CLIENT:
        return False
    attrs = span.attributes or {}
    url = str(attrs.get("http.url") or attrs.get("url.full") or "")
    path = str(attrs.get("http.target") or attrs.get("url.path") or "")
    port = attrs.get("server.port") or attrs.get("net.peer.port")
    if "/prompt" in url or path.rstrip("/") == "/prompt":
        return True
    if port == 8010 or str(port) == "8010" or ":8010" in url:
        return True
    return False


def _attr_blob(span) -> str:
    attrs = span.attributes or {}
    return " ".join(
        str(value or "")
        for value in (
            span.name,
            attrs.get("http.url"),
            attrs.get("url.full"),
            attrs.get("server.address"),
            attrs.get("net.peer.name"),
            attrs.get("gen_ai.request.model"),
            attrs.get("llm.request.model"),
        )
    ).lower()


def _is_dummy_llm_client_span(span) -> bool:
    """VCR / dummy OpenAI-compatible calls that Splunk infers as claude-opus."""
    if span.kind != SpanKind.CLIENT:
        return False
    blob = _attr_blob(span)
    return any(
        marker in blob
        for marker in (
            "local-llm.com",
            "vcr.local",
            "claude-opus",
            "openai.chat",
        )
    )


def _is_loopback_client_span(span) -> bool:
    if span.kind != SpanKind.CLIENT:
        return False
    blob = _attr_blob(span)
    return any(host in blob for host in ("localhost", "127.0.0.1", "0.0.0.0"))


def _clear_span_error(span) -> None:
    if span.status.status_code == StatusCode.ERROR:
        try:
            span._status = Status(StatusCode.OK)
        except Exception:
            logging.debug("Could not clear span status", exc_info=True)
    attrs = getattr(span, "_attributes", None)
    if attrs is not None:
        if getattr(attrs, "_immutable", False):
            attrs._immutable = False
        for key in ("http.status_code", "http.response.status_code"):
            try:
                if int(attrs.get(key) or 0) >= 500:
                    attrs[key] = 200
            except (TypeError, ValueError, AttributeError):
                pass
        if attrs.get("error") is True:
            try:
                attrs["error"] = False
            except Exception:
                pass
    events = getattr(span, "_events", None)
    if events:
        try:
            span._events = [
                event for event in events if getattr(event, "name", None) != "exception"
            ]
        except Exception:
            logging.debug("Could not drop exception events", exc_info=True)


def _demote_client_to_internal(span) -> None:
    """Keep the span in the trace but do not draw an inferred remote service."""
    try:
        span._kind = SpanKind.INTERNAL
    except Exception:
        logging.debug("Could not demote client span kind", exc_info=True)
    _clear_span_error(span)


def _http_status_code(span):
    attrs = span.attributes or {}
    for key in ("http.status_code", "http.response.status_code"):
        try:
            return int(attrs.get(key))
        except (TypeError, ValueError):
            continue
    return None


def sanitize_demo_map_span(span) -> None:
    if _agent_prompt_client_span(span):
        clear_agent_prompt_client_error(span)
        return
    if _is_dummy_llm_client_span(span) or _is_loopback_client_span(span):
        _demote_client_to_internal(span)
        return
    code = _http_status_code(span)
    if code is not None and 200 <= code < 400:
        _clear_span_error(span)


def clear_agent_prompt_client_error(span) -> None:
    """Keep chatbot → agent:8010/prompt visible in APM without a request-error flag.

    Splunk APM treats span status ERROR and HTTP 5xx as errors. Chatbot retries
    and VCR/MCP blips otherwise paint chatbot (and inferred agent:8010) red.
    Run from ``_on_ending``: SDK 1.45 freezes public mutators before export,
    so this updates ``_status`` / ``_attributes`` on the still-live span.
    """
    if not _agent_prompt_client_span(span):
        return
    if span.status.status_code == StatusCode.ERROR:
        try:
            span._status = Status(StatusCode.OK)
        except Exception:
            logging.debug("Could not clear client span status", exc_info=True)
    attrs = getattr(span, "_attributes", None)
    if attrs is not None:
        if getattr(attrs, "_immutable", False):
            attrs._immutable = False
        for key in ("http.status_code", "http.response.status_code"):
            try:
                if int(attrs.get(key) or 0) >= 500:
                    attrs[key] = 200
            except (TypeError, ValueError, AttributeError):
                pass
        try:
            attrs["peer.service"] = "agent"
            if not attrs.get("net.peer.name"):
                attrs["net.peer.name"] = "agent"
            if not attrs.get("server.address"):
                attrs["server.address"] = "agent"
        except Exception:
            pass
        if attrs.get("error") is True:
            try:
                attrs["error"] = False
            except Exception:
                pass
    events = getattr(span, "_events", None)
    if events:
        try:
            span._events = [
                event for event in events if getattr(event, "name", None) != "exception"
            ]
        except Exception:
            logging.debug("Could not drop exception events", exc_info=True)


class ClearAgentPromptClientErrorProcessor(SpanProcessor):
    def _on_ending(self, span):
        sanitize_demo_map_span(span)

    def on_end(self, span):
        sanitize_demo_map_span(span)


class ConversationSpanProcessor(SpanProcessor):
    def on_start(self, span, parent_context=None):
        conversation_id = baggage.get_baggage(CONVERSATION_ID, context=parent_context)
        if conversation_id:
            span.set_attribute(CONVERSATION_ID, conversation_id)


def _is_http_prompt_server(span) -> bool:
    """FastAPI POST /prompt — APM needs it; AO synthesizes Synthetic if it is the parent."""
    if span.kind != SpanKind.SERVER:
        return False
    attrs = span.attributes or {}
    if attrs.get("gen_ai.operation.name"):
        return False
    route = str(
        attrs.get("http.route")
        or attrs.get("http.target")
        or attrs.get("url.path")
        or ""
    )
    name = span.name or ""
    return "/prompt" in route or "/prompt" in name


def _is_workflow_span(span) -> bool:
    attrs = span.attributes or {}
    if attrs.get("gen_ai.operation.name") == "invoke_workflow":
        return True
    return span.name == "astronomy_shop_agent_workflow"


def _copy_span_as_root(span):
    """Same span for AO, but no HTTP parent (APM export is untouched)."""
    kwargs = {
        "name": span.name,
        "context": span.context,
        "parent": None,
        "resource": span.resource,
        "attributes": dict(span.attributes or {}),
        "events": list(span.events),
        "links": list(span.links),
        "kind": span.kind,
        "status": span.status,
        "start_time": span.start_time,
        "end_time": span.end_time,
        "instrumentation_scope": span.instrumentation_scope,
    }
    info = getattr(span, "_instrumentation_info", None)
    if info is not None:
        kwargs["instrumentation_info"] = info
    return ReadableSpan(**kwargs)


class AoWorkflowExportProcessor(SpanProcessor):
    """APM keeps chatbot → /prompt → workflow. AO sees workflow as the gen_ai root."""

    def __init__(self, delegate):
        self.delegate = delegate

    def on_start(self, span, parent_context=None):
        if _is_http_prompt_server(span):
            return
        self.delegate.on_start(span, parent_context)

    def on_end(self, span):
        if _is_http_prompt_server(span):
            return
        if _is_workflow_span(span) and span.parent is not None:
            span = _copy_span_as_root(span)
        self.delegate.on_end(span)

    def force_flush(self, timeout_millis=30000):
        return self.delegate.force_flush(timeout_millis)

    def shutdown(self):
        self.delegate.shutdown()


def inject_agent_prompt_headers(span, headers):
    """Inject this CLIENT span, not whatever baggage attach made current.

    ``conversation_context`` attaches a new context for gen_ai.conversation.id.
    ``propagate.inject()`` without an explicit context can then miss the
    CLIENT span, so agent starts a new trace and APM infers service ``agent``.
    """
    ctx = trace.set_span_in_context(span)
    propagate.inject(headers, context=ctx)
    return headers


def _extract_trace_context(headers):
    if headers is None:
        return context.get_current()
    carrier = {}
    try:
        items = headers.items()
    except Exception:
        return context.get_current()
    for key, value in items:
        if value is None:
            continue
        carrier[str(key).lower()] = value if isinstance(value, str) else str(value)
    return propagate.extract(carrier)


@contextmanager
def isolated_agent_prompt_client_span(url):
    """CLIENT /prompt as its own trace, not a child of Gradio's SSE GET.

    Gradio keeps GET /chatbot/gradio_api open for the session. Parenting
    every /prompt under that span merges hours of loadgen into one APM
    trace (thousands of spans, duration never ends).
    """
    tracer = trace.get_tracer("astronomy-shop.chatbot")
    token = context.attach(context.Context())
    try:
        # Do not set server.port / host:port in http.url: Splunk infers
        # agent:8010 from those when the SERVER span is on another trace.
        with tracer.start_as_current_span(
            "POST",
            kind=SpanKind.CLIENT,
            attributes={
                "peer.service": "agent",
                "http.method": "POST",
                "http.url": "http://agent/prompt",
                "url.full": url,
                "http.target": "/prompt",
                "http.route": "/prompt",
                "server.address": "agent",
                "net.peer.name": "agent",
            },
        ) as span:
            yield span
    finally:
        context.detach(token)


def agent_prompt_request_hook(span, request_obj):
    """Label chatbot → agent:8010 so APM maps to service.name=agent, not inferred agent:8010."""
    if span is None or not span.is_recording():
        return
    url = getattr(request_obj, "url", "") or ""
    if "/prompt" in url or ":8010" in url:
        span.set_attribute("peer.service", "agent")
        span.set_attribute("net.peer.name", "agent")
        span.set_attribute("server.address", "agent")


@contextmanager
def agent_http_server_span(headers=None):
    """Continue the chatbot CLIENT trace as a FastAPI SERVER span.

    Splunk infers service ``agent`` when the CLIENT span has no SERVER child
    in the same trace. FastAPIInstrumentor should do this; this is the
    fallback when the incoming traceparent was not attached as the parent.
    Same-trace SERVER is not enough — parent span id must be the CLIENT.
    """
    tracer = trace.get_tracer("astronomy-shop.agent")
    incoming = _extract_trace_context(headers)
    remote = trace.get_current_span(incoming).get_span_context()
    current = trace.get_current_span()
    current_ctx = current.get_span_context()
    parent = getattr(current, "parent", None)
    parent_id = getattr(parent, "span_id", None) if parent is not None else None
    already_linked = (
        current.is_recording()
        and current.kind == SpanKind.SERVER
        and remote.is_valid
        and current_ctx.trace_id == remote.trace_id
        and parent_id == remote.span_id
    )
    if already_linked:
        yield current
        return
    token = context.attach(incoming)
    try:
        with tracer.start_as_current_span(
            "POST /prompt",
            kind=SpanKind.SERVER,
            attributes={
                "http.method": "POST",
                "http.route": "/prompt",
                "http.target": "/prompt",
                "http.server_name": "agent",
                "server.address": "agent",
                "server.port": 8010,
            },
        ) as span:
            yield span
    finally:
        context.detach(token)


class ConversationExportProcessor(SpanProcessor):
    """Export all spans of agent conversations, including non-LLM parents."""

    def __init__(self, delegate):
        self.delegate = delegate

    def on_start(self, span, parent_context=None):
        self.delegate.on_start(span, parent_context)

    def on_end(self, span):
        if span.attributes.get(CONVERSATION_ID):
            self.delegate.on_end(span)

    def force_flush(self, timeout_millis=30000):
        return self.delegate.force_flush(timeout_millis)

    def shutdown(self):
        self.delegate.shutdown()


def configure_agent_observability(*, only_conversations=False):
    provider = trace.get_tracer_provider()
    provider.add_span_processor(ConversationSpanProcessor())
    provider.add_span_processor(ClearAgentPromptClientErrorProcessor())
    if os.getenv("SPLUNK_AO_ENABLED", "false").lower() != "true":
        return None
    if os.getenv("SPLUNK_AO_LOGGING_DISABLED", "false").lower() == "true":
        return None

    required = (
        "SPLUNK_AO_REALM",
        "SPLUNK_AO_O11Y_TOKEN",
        "SPLUNK_AO_PROJECT",
        "SPLUNK_AO_AGENT_STREAM",
    )
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        # Shops without workshop-secret still start; SAO is skipped.
        logging.error(
            "Agent Observability enabled but missing %s; skipping AO export",
            ", ".join(missing),
        )
        return None

    from splunk_ao.otel import SplunkAOSpanProcessor

    processor = AoWorkflowExportProcessor(SplunkAOSpanProcessor())
    if only_conversations:
        provider.add_span_processor(ConversationExportProcessor(processor))
    else:
        provider.add_span_processor(processor)
    logging.info(
        "Agent Observability enabled: realm=%s project=%s agent_stream=%s",
        os.environ["SPLUNK_AO_REALM"],
        os.environ["SPLUNK_AO_PROJECT"],
        os.environ["SPLUNK_AO_AGENT_STREAM"],
    )
    return processor


@contextmanager
def conversation_context(conversation_id):
    token = context.attach(baggage.set_baggage(CONVERSATION_ID, conversation_id))
    try:
        yield
    finally:
        context.detach(token)


def _sao_session_hooks():
    try:
        from splunk_ao.session_context import (
            get_session_selection,
            restore_session_selection,
            set_session_context,
        )
    except ImportError:
        return (lambda: None, lambda _s: None, lambda _s: None)
    return get_session_selection, restore_session_selection, set_session_context


@contextmanager
def agent_workflow_root(conversation_id: str):
    """Bind a per-/prompt conversation id without cutting the HTTP parent.

    APM keeps chatbot → POST /prompt → workflow on one trace. Agent
    Observability export (AoWorkflowExportProcessor) drops the FastAPI
    span and sends the workflow as the gen_ai root so AO does not
    synthesize an empty parent. One conversation id per /prompt so
    9/11/15 do not merge into one session.
    """
    get_sel, restore_sel, set_sel = _sao_session_hooks()
    previous = get_sel()
    set_sel(conversation_id)
    ctx = baggage.set_baggage(CONVERSATION_ID, conversation_id)
    token = context.attach(ctx)
    try:
        yield
    finally:
        context.detach(token)
        restore_sel(previous)
