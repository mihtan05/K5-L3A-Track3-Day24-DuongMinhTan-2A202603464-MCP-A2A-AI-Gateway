"""Minimal MCP Apps host for local demos: http://127.0.0.1:8770/?case=L3A_MOCK_022

Plays the host side of ext-apps (ui/initialize, tool-input, tool-result, tools/call proxy) and
talks to the case-review server in-process. Demo only: the iframe gets allow-same-origin so
``&autoflag=REASON`` can press the view's own "Flag case" button for a scripted screenshot.

    python -m case_review.dev_host --root .
"""

from __future__ import annotations

import argparse
import contextlib
from pathlib import Path

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>case-review dev host</title>
<style>body{font:14px system-ui;margin:0}header{padding:8px 16px;background:#1a3355;color:#fff}
iframe{border:0;width:100%;height:600px;display:block}</style></head>
<body><header>MCP Apps dev host · case-review · <span id="who"></span></header>
<iframe id="view" sandbox="allow-scripts allow-same-origin allow-forms" src="/ui"></iframe>
<script>
"use strict";
const params = new URLSearchParams(location.search);
const caseId = params.get("case") || "L3A_MOCK_001";
const autoflag = params.get("autoflag");
document.getElementById("who").textContent = caseId;
const frame = document.getElementById("view");
const post = (m) => frame.contentWindow.postMessage({jsonrpc: "2.0", ...m}, "*");
async function callTool(name, args) {
  const r = await fetch("/call", {method: "POST", headers: {"content-type": "application/json"},
                                  body: JSON.stringify({name, arguments: args})});
  return r.json();
}
window.addEventListener("message", async (event) => {
  if (event.source !== frame.contentWindow) return;
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.method === "ui/initialize") {
    post({id: m.id, result: {protocolVersion: "2026-01-26",
          hostInfo: {name: "case-review-dev-host", version: "1.0.0"},
          hostCapabilities: {serverTools: {}}, hostContext: {theme: "light"}}});
  } else if (m.method === "ui/notifications/initialized") {
    const args = {case_id: caseId};
    post({method: "ui/notifications/tool-input", params: {arguments: args}});
    post({method: "ui/notifications/tool-result", params: await callTool("review_case", args)});
    if (autoflag) setTimeout(() => {
      const doc = frame.contentDocument;
      doc.querySelector("input").value = autoflag;
      doc.querySelector("button").click();
    }, 300);
  } else if (m.method === "tools/call") {
    post({id: m.id, result: await callTool(m.params.name, m.params.arguments)});
  } else if (m.method === "ui/notifications/size-changed") {
    frame.style.height = (m.params.height + 20) + "px";
  }
});
</script></body></html>"""


def build_app(root: Path) -> Starlette:
    state: dict[str, Client] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        async with Client(build_server(root)) as client:
            state["client"] = client
            yield

    async def host(_request: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML)

    async def ui(_request: Request) -> HTMLResponse:
        result = await state["client"].read_resource(UI_URI)
        return HTMLResponse(result.contents[0].text)

    async def call(request: Request) -> JSONResponse:
        body = await request.json()
        result = await state["client"].call_tool(body["name"], body.get("arguments") or {})
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(routes=[Route("/", host), Route("/ui", ui), Route("/call", call,
                                                                     methods=["POST"])],
                     lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review dev host")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    uvicorn.run(build_app(Path(args.root)), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
