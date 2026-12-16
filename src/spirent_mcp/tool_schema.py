"""Publish concise tool schemas without changing the Pydantic input models."""
from mcp.server.fastmcp import FastMCP
from mcp.types import Tool


def _compact(schema: dict, generated_title: str) -> dict:
    # Only visit schema nodes. A property named 'title' or a default containing
    # a 'title' key is application data, not a schema annotation.
    result = schema.copy()
    if result.get("title") == generated_title:
        del result["title"]
    for group in ("$defs", "properties"):
        if group in schema:
            result[group] = {
                key: _compact(value, key if group == "$defs" else key.replace("_", " ").title())
                for key, value in schema[group].items()
            }
    return result


class TestCenterMCP(FastMCP):
    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = _compact(tool.inputSchema, f"{tool.name}Arguments")
        return tools
