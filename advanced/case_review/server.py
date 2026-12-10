"""MCP Apps server ``case-review``: a human reviews agent outputs before submission.

Read-only over ``outputs/`` and ``traces/``; the only write is ``review/flags.jsonl``.
It never talks to the Evidence Gateway and never creates or edits ``ev_...`` refs.

    python -m case_review.server --root .                 # stdio (for an MCP host)
    python -m case_review.server --root . --http 8765     # streamable HTTP at /mcp
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "unlinked"
HTML = (Path(__file__).with_name("review.html")).read_text(encoding="utf-8")


class Store:
    """File access for one repo root. Every case_id is validated before it touches a path."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"

    def check_case_id(self, case_id: str) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}")
        if not (self.outputs / f"{case_id}.json").is_file():
            raise ToolError(f"no output for case {case_id}")
        return case_id

    def case_ids(self) -> list[str]:
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        return json.loads((self.outputs / f"{case_id}.json").read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        lines = self.flags_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]


def review(store: Store, case_id: str) -> dict[str, Any]:
    """Everything a reviewer needs for one case, built only from outputs/ and traces/."""
    out = store.output(case_id)
    events = store.trace(case_id)
    consumers: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs") or []:
                consumers.setdefault(ref, []).append(f"{event['actor']}:{event.get('tool_name')}")
    evidence = [{"evidence_ref": ref, "consumed_by": consumers.get(ref) or [UNLINKED]}
                for ref in out.get("evidence_refs", [])]
    fin = out["financial_resolution"]
    return {
        "case_id": case_id,
        "assessment": out["assessment"],
        "recommended_refund_brl": fin["recommended_refund_brl"],
        "refund_lines": fin["refund_lines"],
        "responsible_parties": out["root_cause_analysis"]["responsible_parties"],
        "data_conflicts": out["data_conflicts"],
        "resolution_actions": out["resolution_actions"],
        "timeline": [{"at": e["occurred_at"], "actor": e["actor"], "event_type": e["event_type"],
                      "target": e.get("target"), "decision_code": e.get("decision_code"),
                      "tool_name": e.get("tool_name")} for e in events],
        "evidence": evidence,
        "unlinked_refs": [e["evidence_ref"] for e in evidence if e["consumed_by"] == [UNLINKED]],
        "flags": [f for f in store.flags() if f["case_id"] == case_id],
    }


def summary_text(data: dict[str, Any]) -> str:
    """Text fallback for hosts without MCP Apps support."""
    a = data["assessment"]
    lines = [
        f"{data['case_id']}: {a['primary_issue']} / {a['case_status']} "
        f"(confidence {a['confidence']})",
        f"Refund: {data['recommended_refund_brl']} BRL in {len(data['refund_lines'])} line(s)",
        f"Data conflicts: {len(data['data_conflicts'])}; trace events: {len(data['timeline'])}",
        f"Evidence refs: {len(data['evidence'])}, unlinked: {len(data['unlinked_refs'])}",
    ]
    lines += [f"  UNLINKED {ref}" for ref in data["unlinked_refs"]]
    return "\n".join(lines)


def build_server(root: Path) -> MCPServer:
    store = Store(root)
    apps = Apps()
    apps.add_html_resource(UI_URI, HTML, name="case-review", title="Case review",
                           description="Review one case: verdict, refund, trace, evidence.")

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Show one case for human review: assessment, refund lines, "
               "responsible parties, data conflicts, trace timeline and evidence links.")
    def review_case(case_id: str) -> CallToolResult:
        data = review(store, store.check_case_id(case_id))
        return CallToolResult(content=[TextContent(type="text", text=summary_text(data))],
                              structured_content=data)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Mark a case for re-review (UI only). Idempotent per "
               "(case_id, reason_code). Writes review/flags.jsonl, never outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        store.check_case_id(case_id)
        if not isinstance(reason_code, str) or not REASON_PATTERN.fullmatch(reason_code):
            raise ToolError(f"invalid reason_code {reason_code!r}")
        existing = next((f for f in store.flags()
                         if f["case_id"] == case_id and f["reason_code"] == reason_code), None)
        created = existing is None
        if created:
            existing = {"case_id": case_id, "reason_code": reason_code,
                        "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
            store.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with store.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(existing, separators=(",", ":")) + "\n")
        verb = "flagged" if created else "already flagged"
        return CallToolResult(
            content=[TextContent(type="text", text=f"{case_id} {verb}: {reason_code}")],
            structured_content={**existing, "created": created})

    server = MCPServer("case-review", extensions=[apps],
                       instructions="Read-only review of day24 outputs and traces.")

    @server.tool(description="All case ids with primary issue, status, confidence, refund.")
    def list_cases() -> dict[str, Any]:
        rows = []
        for cid in store.case_ids():
            out = store.output(cid)
            rows.append({"case_id": cid, **out["assessment"],
                         "refund_brl": out["financial_resolution"]["recommended_refund_brl"],
                         "data_conflicts": len(out["data_conflicts"])})
        return {"cases": rows}

    @server.tool(description="Cases flagged for re-review by an operator.")
    def list_flagged() -> dict[str, Any]:
        return {"flags": store.flags()}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".")
    parser.add_argument("--http", type=int, default=None, help="serve streamable HTTP on PORT")
    args = parser.parse_args()
    server = build_server(Path(args.root))
    if args.http:
        import uvicorn
        from starlette.middleware.cors import CORSMiddleware

        # Browser hosts (ext-apps basic-host on :8080) call /mcp cross-origin.
        # shortcut: localhost-only origins, fine for a local review tool; tighten for deployment.
        app = CORSMiddleware(server.streamable_http_app(),
                             allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
                             allow_methods=["*"], allow_headers=["*"],
                             expose_headers=["mcp-session-id", "mcp-protocol-version"])
        uvicorn.run(app, host="127.0.0.1", port=args.http)
    else:
        server.run()


if __name__ == "__main__":
    main()
