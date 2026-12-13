"""Expose the existing local upgrade reviewer over MCP stdio. No path or network tools."""
import asyncio
import json
from pathlib import Path
import re
import shutil
import subprocess

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from pydantic import BaseModel, Field, ValidationError, field_validator

CLI = Path(__file__).resolve().with_name("cli.mjs")
NODE = shutil.which("node")
MAX_BYTES = 512 * 1024


class SourceFile(BaseModel, extra="forbid", strict=True):
    name: str = Field(max_length=200, description="Relative label only, e.g. src/app.py.")
    source: str = Field(description="Inline Python source. Never executed.")

    @field_validator("name")
    @classmethod
    def relative_label(cls, name):
        if not name.endswith(".py") or any(
            part in {".", ".."} or not re.fullmatch(r"[\w.-]+", part)
            for part in name.split("/")
        ):
            raise ValueError("Expected a relative .py label")
        return name


class Review(BaseModel, extra="forbid", strict=True):
    before: str = Field(description="Inline requirements.txt before upgrade. Use package==version.")
    after: str = Field(description="Inline requirements.txt after upgrade. Use package==version.")
    files: list[SourceFile] = Field(max_length=40)

    @field_validator("before", "after")
    @classmethod
    def pins_only(cls, text):
        for line in text.splitlines():
            pin = line.partition("#")[0].strip()
            if pin and not re.fullmatch(r"[\w.-]+\s*==\s*[\w.+-]+", pin):
                raise ValueError("Only inline pins are supported")
        return text


TOOL = types.Tool(
    name="review_upgrade",
    description="Check exact dependency upgrades against local evidence. Supply content only, "
                "up to 40 Python files and 512 KiB UTF-8 JSON. No file reads from arguments.",
    inputSchema=Review.model_json_schema(),
    annotations=types.ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False),
)


def failure(message):
    return types.CallToolResult(content=[types.TextContent(text=message)], isError=True)


def review_upgrade(arguments):
    # Never echo validation errors, child stderr, or submitted source to the caller.
    try:
        review = Review.model_validate(arguments)
    except ValidationError:
        return failure("Expected inline package==version lists and up to 40 {name, source} files.")
    payload = review.model_dump_json().encode("utf-8")
    if len(payload) > MAX_BYTES:
        return failure("Input exceeds 512 KiB of UTF-8 JSON.")
    if not NODE:
        return failure("Node.js is unavailable.")
    try:
        result = subprocess.run(
            [NODE, str(CLI)], input=payload + b"\n", stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
    except subprocess.TimeoutExpired:
        return failure("Review timed out.")
    except OSError:
        return failure("Could not launch the review process.")
    if result.returncode:
        return failure("Review process failed.")
    try:
        report = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return failure("Invalid review response.")
    return types.CallToolResult(
        content=[types.TextContent(text=result.stdout.decode("utf-8").strip())],
        structuredContent=report,
    )


async def list_tools(context, params):
    return types.ListToolsResult(tools=[TOOL])


async def call_tool(context, params):
    if params.name != TOOL.name:
        return failure("Unknown tool.")
    return await asyncio.to_thread(review_upgrade, params.arguments)


async def main():
    server = Server("upgrade-review", version="1.0.0", on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
