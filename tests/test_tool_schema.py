"""Check the public MCP tool definitions before and after removing generated labels."""
import asyncio

from mcp.server.fastmcp import FastMCP

from spirent_mcp.server import mcp
from spirent_mcp.tool_schema import _compact


def test_published_inputs_only_drop_title_annotations():
    async def list_inputs():
        original = [tool.model_copy(deep=True) for tool in await FastMCP.list_tools(mcp)]
        published = await mcp.list_tools()
        assert original == await FastMCP.list_tools(mcp)
        return original, published

    original, published = asyncio.run(list_inputs())
    for raw, tool in zip(original, published, strict=True):
        schema = raw.inputSchema
        assert schema.pop("title") == f"{tool.name}Arguments"
        for model in [schema, *schema.get("$defs", {}).values()]:
            model.pop("title", None)
            for field in model.get("properties", {}).values():
                field.pop("title", None)
        assert tool == raw


def test_keep_custom_labels_and_literal_title_values():
    fields = {
        "title": {"title": "Title", "type": "string", "enum": ["title", "Title"]},
        "options": {"title": "Rendering options", "default": {"title": "Title"}},
    }
    props = _compact({"properties": fields}, "Arguments")["properties"]
    assert props["title"] == {"type": "string", "enum": ["title", "Title"]}
    assert props["options"] == fields["options"]
    assert fields["title"]["title"] == "Title"
