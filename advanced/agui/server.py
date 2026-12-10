"""AG-UI web app: POST /agent streams SSE events, GET / serves the two-pane UI.

    day24 mock-server --fault-rate 0.05          # terminal 1 (Evidence Gateway)
    python -m agui.server --root ..              # terminal 2, from advanced/
    open http://127.0.0.1:8780/?case=L3A_MOCK_022
"""

from __future__ import annotations

import argparse
import contextlib
from pathlib import Path

import uvicorn
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .agent import Deps, load_case_from, run_agent

INDEX = Path(__file__).with_name("index.html")


def mcp_gateway_factory(root: Path, contracts: Contracts):
    settings = Settings.load(root)

    @contextlib.asynccontextmanager
    async def open_gateway():
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as raw:
            yield ResilientGateway(raw)

    return open_gateway


def build_app(deps: Deps, case_ids: list[str]) -> Starlette:
    encoder = EventEncoder()

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(INDEX.read_text(encoding="utf-8"))

    async def cases(_request: Request) -> JSONResponse:
        return JSONResponse(case_ids)

    async def agent(request: Request) -> StreamingResponse:
        run = RunAgentInput.model_validate(await request.json())

        async def stream():
            async for event in run_agent(run, deps):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI investigation timeline + chat")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8780)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    contracts = Contracts(root / "contracts" / "schemas")
    deps = Deps(
        load_case=load_case_from(root),
        open_gateway=mcp_gateway_factory(root, contracts),
        # demo trace stays out of the graded traces/trace.jsonl
        trace_writer=TraceWriter(root / "traces" / "agui-trace.jsonl", contracts),
        solver=solve_case,
    )
    case_ids = sorted(p.stem for p in (root / "inputs").glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))
    uvicorn.run(build_app(deps, case_ids), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
