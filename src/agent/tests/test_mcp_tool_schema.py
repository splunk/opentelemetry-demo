# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""MCP LangChain wrappers must keep FastMCP inputSchema (get_ads.category)."""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "agent" / "src"))

from agents.mcp_client import _args_schema_from_mcp, load_mcp_tools


_GET_ADS_SCHEMA = {
    "type": "object",
    "properties": {"category": {"type": "string"}},
    "required": ["category"],
}

_TELESCOPE_SCHEMA = {
    "type": "object",
    "properties": {"age": {"type": "integer"}},
    "required": ["age"],
}


class McpToolSchemaTests(unittest.TestCase):
    def test_get_ads_schema_requires_category_not_tool_name(self):
        schema = _args_schema_from_mcp("get_ads", _GET_ADS_SCHEMA).model_json_schema()
        self.assertIn("category", schema.get("properties", {}))
        self.assertIn("category", schema.get("required", []))
        self.assertNotIn("tool_name", schema.get("properties", {}))

    def test_get_telescope_for_age_schema_requires_age(self):
        schema = _args_schema_from_mcp(
            "get_telescope_for_age", _TELESCOPE_SCHEMA
        ).model_json_schema()
        self.assertIn("age", schema.get("properties", {}))
        self.assertIn("age", schema.get("required", []))
        self.assertNotIn("tool_name", schema.get("properties", {}))

    def test_no_arg_tool_has_empty_properties(self):
        schema = _args_schema_from_mcp(
            "list_products",
            {"type": "object", "properties": {}},
        ).model_json_schema()
        self.assertNotIn("tool_name", schema.get("properties", {}))
        self.assertNotIn("category", schema.get("properties", {}))

    def test_load_mcp_tools_forwards_category_and_kwargs(self):
        client = AsyncMock()
        client.list_tools = AsyncMock(
            return_value=SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="get_ads",
                        description="Fetch promotional ads for Astronomy Shop homepage.",
                        inputSchema=_GET_ADS_SCHEMA,
                    )
                ]
            )
        )
        client.call_tool = AsyncMock(
            return_value=SimpleNamespace(
                isError=False,
                content=[SimpleNamespace(text='[{"text":"Roof Binoculars"}]')],
            )
        )

        tools = asyncio.run(load_mcp_tools(client))
        self.assertEqual(len(tools), 1)
        tool = tools[0]
        dumped = tool.args_schema.model_json_schema()
        self.assertIn("category", dumped.get("properties", {}))
        self.assertIn("category", dumped.get("required", []))
        self.assertNotIn("tool_name", dumped.get("properties", {}))

        result = asyncio.run(tool.ainvoke({"category": "binoculars"}))
        client.call_tool.assert_awaited_once_with(
            "get_ads", {"category": "binoculars"}
        )
        self.assertIn("Roof Binoculars", result)


if __name__ == "__main__":
    unittest.main()
