# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from genai.mcp_instrumentor_compat import (
    alias_mcp_streamablehttp_client,
    rebind_mcp_streamable_http_client,
)


class McpInstrumentorCompatTests(unittest.TestCase):
    def test_alias_exposes_old_sdk_name(self):
        try:
            import mcp.client.streamable_http as streamable_http
        except ImportError:
            self.skipTest("mcp is not installed")
        if not hasattr(streamable_http, "streamable_http_client"):
            self.skipTest("mcp has no streamable_http_client")
        original = streamable_http.streamable_http_client
        if hasattr(streamable_http, "streamablehttp_client"):
            delattr(streamable_http, "streamablehttp_client")
        self.addCleanup(
            lambda: setattr(
                streamable_http, "streamable_http_client", original
            )
        )
        alias_mcp_streamablehttp_client()
        self.assertIs(streamable_http.streamablehttp_client, original)

    def test_rebind_points_new_name_at_wrapper(self):
        try:
            import mcp.client.streamable_http as streamable_http
        except ImportError:
            self.skipTest("mcp is not installed")
        original = getattr(streamable_http, "streamable_http_client", None)
        if original is None:
            self.skipTest("mcp has no streamable_http_client")
        wrapper = MagicMock(name="instrumented")
        streamable_http.streamablehttp_client = wrapper
        streamable_http.streamable_http_client = original
        self.addCleanup(
            lambda: setattr(
                streamable_http, "streamable_http_client", original
            )
        )
        rebind_mcp_streamable_http_client()
        self.assertIs(streamable_http.streamable_http_client, wrapper)


if __name__ == "__main__":
    unittest.main()
