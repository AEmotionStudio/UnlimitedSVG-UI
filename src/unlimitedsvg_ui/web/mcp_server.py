"""The workspace's tools as an MCP server.

Served by the workspace itself at /mcp (streamable HTTP), so an MCP client
edits the same documents the page shows, through the same operations, with the
same undo history. There is no second process and no second copy of anything.

Local only. The MCP package refuses requests whose Host or Origin header is not
this machine, which stops a web page elsewhere from reaching the server through
the browser.
"""

import base64

import anyio
import mcp.types as types
from fastapi import HTTPException
from mcp.server.lowlevel import Server

from .. import __version__, tools
from ..score import render_png

INSTRUCTIONS = (
    "UnlimitedSVG-UI turns images into editable SVG and edits the result. Start with list_documents, or convert_image "
    "to make a new document. Call get_outline before changing a document: it lists each element with its uid, "
    "name and box. Positions and sizes are in the sheet's own units; y grows downward. Every change can be "
    "taken back with undo. Call render to see the document. Changes appear at once in the UnlimitedSVG-UI page if it is open."
)
RENDER = types.Tool(
    name="render", description="A picture of the document as it is now, as a PNG.",
    input_schema={"type": "object", "additionalProperties": False, "required": ["document"], "properties": {
        "document": {"type": "string", "description": "The document's id, from list_documents."},
        "width": {"type": "number", "description": "Width in pixels, 128 to 2048. Default 768."}}},
    annotations=types.ToolAnnotations(read_only_hint=True))


def build(space):
    """An MCP server over a workspace. Returns (server, ASGI routes to add to the app)."""

    async def list_tools(context, params):
        listed = [types.Tool(name=tool.name, description=tool.description, input_schema=tools.schema(tool, with_document=True),
                             annotations=types.ToolAnnotations(read_only_hint=not tool.edits and tool.name != "convert_image",
                                                               destructive_hint=tool.name == "delete",
                                                               open_world_hint=False))
                  for tool in tools.TOOLS]
        return types.ListToolsResult(tools=listed + [RENDER])

    def run(name, arguments):
        arguments = dict(arguments or {})
        document = arguments.pop("document", None)
        if name == "render":
            try:
                width = int(min(2048, max(128, float(arguments.get("width") or 768))))
                return render_png(space.export_svg(str(document)), width)
            except HTTPException as error:
                return f"Error: {error.detail}"
            except (TypeError, ValueError):
                return "Error: 'width' must be a number."
        return tools.call(tools.Session(space, str(document) if document else None), name, arguments)

    async def call_tool(context, params):
        result = await anyio.to_thread.run_sync(run, params.name, params.arguments)
        if isinstance(result, bytes):
            return types.CallToolResult(content=[types.ImageContent(type="image", mime_type="image/png",
                                                                    data=base64.b64encode(result).decode())])
        return types.CallToolResult(content=[types.TextContent(type="text", text=result)],
                                    is_error=result.startswith("Error: "))

    server = Server("unlimitedsvg-ui", version=__version__, title="UnlimitedSVG-UI", instructions=INSTRUCTIONS,
                    on_list_tools=list_tools, on_call_tool=call_tool)
    # Stateless, plain JSON replies: every call stands alone, which is all these tools need.
    routes = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True).routes
    return server, routes
