"""In-process tests for the case-review MCP Apps server (no network, no Evidence Gateway)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_review.server import UI_URI, build_server  # noqa: E402

pytestmark = pytest.mark.anyio
CID = "L3A_MOCK_001"
LINKED, UNLINKED = "ev_MOCK_" + "a" * 24, "ev_MOCK_" + "b" * 24


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "case_id": CID,
        "assessment": {"primary_issue": "canceled_order_paid", "case_status": "action_required",
                       "confidence": 0.9},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": [
            {"party_type": "platform", "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 56.47,
                                 "refund_lines": [{"reason_code": "FULL_REFUND_CANCELED",
                                                   "amount_brl": 56.47, "entity_id": "o1"}]},
        "resolution_actions": ["REFUND_FULL_AMOUNT"],
    }
    (tmp_path / "outputs" / f"{CID}.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {"case_id": CID, "event_type": "case_received", "actor": "coordinator",
         "occurred_at": "2026-12-10T04:56:32.000001Z"},
        {"case_id": CID, "event_type": "tool_result_consumed", "actor": "order-agent",
         "tool_name": "get_order", "evidence_refs": [LINKED],
         "occurred_at": "2026-12-10T04:56:32.000002Z"},
        {"case_id": "L3A_MOCK_002", "event_type": "tool_result_consumed", "actor": "x",
         "tool_name": "get_order", "evidence_refs": [UNLINKED],  # other case: must not link
         "occurred_at": "2026-12-10T04:56:32.000003Z"},
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return tmp_path


async def test_tools_carry_ui_meta(root: Path) -> None:
    async with Client(build_server(root)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]


async def test_ui_resource_mime(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.read_resource(UI_URI)
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    assert "ui/initialize" in content.text and "innerHTML" not in content.text


async def test_review_detects_unlinked_ref(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": CID})
    data = result.structured_content
    assert not result.is_error
    assert data["unlinked_refs"] == [UNLINKED]
    by_ref = {e["evidence_ref"]: e["consumed_by"] for e in data["evidence"]}
    assert by_ref[LINKED] == ["order-agent:get_order"]
    assert len(data["timeline"]) == 2  # only this case's events
    assert "UNLINKED" in result.content[0].text  # text fallback for non-Apps hosts


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "l3a_mock_001", "L3A_MOCK_999"])
async def test_bad_case_id_rejected(root: Path, bad: str) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": bad})
    assert result.is_error


async def test_flag_case_idempotent_and_outputs_untouched(root: Path) -> None:
    before = (root / "outputs" / f"{CID}.json").read_bytes()
    async with Client(build_server(root)) as client:
        args = {"case_id": CID, "reason_code": "CHECK_REFUND"}
        first = await client.call_tool("flag_case", args)
        second = await client.call_tool("flag_case", args)
        bad = await client.call_tool("flag_case", {"case_id": CID, "reason_code": "bad code"})
        flagged = await client.call_tool("list_flagged", {})
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert bad.is_error
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert len(flagged.structured_content["flags"]) == 1
    assert (root / "outputs" / f"{CID}.json").read_bytes() == before
