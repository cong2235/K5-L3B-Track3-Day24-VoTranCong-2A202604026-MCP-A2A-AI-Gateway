"""Starlette app: ``POST /agent`` streams AG-UI events over SSE; ``GET /`` is the two-pane UI."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from ag_ui.core import RunAgentInput
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.workflow import solve_case

from .runner import AguiService, run_agent

INDEX = Path(__file__).with_name("index.html")


def build_app(service: AguiService) -> Starlette:
    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(INDEX.read_text(encoding="utf-8"))

    async def cases(_: Request) -> JSONResponse:
        return JSONResponse({"case_ids": service.case_ids()})

    async def agent(request: Request) -> StreamingResponse | JSONResponse:
        try:
            run = RunAgentInput.model_validate(await request.json())
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"invalid RunAgentInput: {exc}"[:300]}, status_code=422)
        return StreamingResponse(run_agent(service, run), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def default_service(root: Path) -> AguiService:
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")

    @asynccontextmanager
    async def gateway() -> AsyncIterator[ResilientGateway]:
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as raw:
            yield ResilientGateway(raw)

    return AguiService(root, solve_case, gateway)


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="AG-UI timeline + chat over your solve_case")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8003)
    args = parser.parse_args()
    uvicorn.run(build_app(default_service(Path(args.root))), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
