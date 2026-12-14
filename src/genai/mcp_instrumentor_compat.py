# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Make Traceloop/OTel MCP instrumentation see streamable_http_client.

opentelemetry-instrumentation-mcp==0.63.1 wraps
``mcp.client.streamable_http.streamablehttp_client`` (old SDK name). The MCP
Python SDK renamed that to ``streamable_http_client``, so instrument() logs
``has no attribute 'streamablehttp_client'`` and MCP transport spans never
attach.

Call ``alias_mcp_streamablehttp_client()`` before ``Traceloop.init()``, then
``rebind_mcp_streamable_http_client()`` after so our imports use the wrapper.
"""

import logging

logger = logging.getLogger(__name__)


def alias_mcp_streamablehttp_client():
    try:
        import mcp.client.streamable_http as streamable_http
    except ImportError:
        return
    current = getattr(streamable_http, "streamable_http_client", None)
    if current is None:
        return
    if not hasattr(streamable_http, "streamablehttp_client"):
        streamable_http.streamablehttp_client = current
        logger.info(
            "Aliased mcp streamablehttp_client -> streamable_http_client "
            "for OTel MCP instrumentor"
        )


def rebind_mcp_streamable_http_client():
    try:
        import mcp.client.streamable_http as streamable_http
    except ImportError:
        return
    wrapped = getattr(streamable_http, "streamablehttp_client", None)
    if wrapped is None:
        return
    if getattr(streamable_http, "streamable_http_client", None) is not wrapped:
        streamable_http.streamable_http_client = wrapped
        logger.info("Rebound streamable_http_client to the instrumented wrapper")
