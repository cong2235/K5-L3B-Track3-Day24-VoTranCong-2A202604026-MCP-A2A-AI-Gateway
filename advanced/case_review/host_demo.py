"""Tiny local MCP Apps host for demos: ``python -m advanced.case_review.host_demo``.

The page embeds the ``ui://case-review/review.html`` resource in a sandboxed iframe and relays the
view's ``tools/call`` to the case-review server through an in-process MCP client. It is a stand-in
for a real host such as ``examples/basic-host`` of the ext-apps repo.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import RESOURCE_URI, build_server


def build_host(root: Path) -> Starlette:
    server = build_server(root)

    async def page(_: Request) -> HTMLResponse:
        return HTMLResponse(Path(__file__).with_name("host_demo.html").read_text(encoding="utf-8"))

    async def ui(_: Request) -> HTMLResponse:
        async with Client(server) as client:
            return HTMLResponse((await client.read_resource(RESOURCE_URI)).contents[0].text)

    async def cases(_: Request) -> JSONResponse:
        async with Client(server) as client:
            result = await client.call_tool("list_cases", {})
        return JSONResponse(result.structured_content)

    async def call(request: Request) -> JSONResponse:
        body = await request.json()
        async with Client(server) as client:
            result = await client.call_tool(body["name"], body.get("arguments") or {})
        return JSONResponse({"content": [c.model_dump() for c in result.content],
                             "structuredContent": result.structured_content,
                             "isError": bool(result.is_error)})

    return Starlette(routes=[Route("/", page), Route("/ui", ui), Route("/cases", cases),
                             Route("/call", call, methods=["POST"])])


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Demo host for the case-review MCP App")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8004)
    args = parser.parse_args()
    uvicorn.run(build_host(Path(args.root)), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
