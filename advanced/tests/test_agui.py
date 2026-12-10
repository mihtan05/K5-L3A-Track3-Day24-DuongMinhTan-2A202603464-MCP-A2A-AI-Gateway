"""AG-UI stream tests: the real solve_case over a fake in-memory evidence source."""

from __future__ import annotations

import contextlib
import copy
import json
import secrets
import sys
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import EventType, RunAgentInput, UserMessage
from ag_ui.encoder import EventEncoder

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "advanced"))
from agui.agent import Deps, run_agent  # noqa: E402

from student_agent.contracts import Contracts  # noqa: E402
from student_agent.resilience import ResilientGateway, RetryPolicy  # noqa: E402
from student_agent.trace import TraceWriter  # noqa: E402
from student_agent.workflow import solve_case  # noqa: E402

pytestmark = pytest.mark.anyio
CID, ORDER = "L3A_MOCK_001", "82b564e3b8efa4e060e5c950cb6fa9ad"
CASE = {"case_id": CID, "channel": "email", "received_at": "2018-07-21T10:32:58Z",
        "customer_id": "c1", "referenced_order_ids": [ORDER],
        "customer_message": f"My order {ORDER} was canceled but I was still charged R$ 56.47."}
DATA = {
    "get_order": ("order", {"order_id": ORDER, "order_status": "canceled",
                            "order_delivered_customer_date": None,
                            "order_estimated_delivery_date": "2018-08-10 00:00:00"}),
    "get_refunds": ("refund", {"order_id": ORDER, "found": True, "refunds": []}),
    "get_payments": ("payment", {"order_id": ORDER, "found": True, "payments": [
        {"payment_reference": "pay_1", "authorization_id": "auth_1", "payment_sequential": 1,
         "payment_value": 56.47, "status": "captured"}]}),
    "get_policy": ("policy", {"topic": "refund"}),
}
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed",
            "case_finalized"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeSource:
    """In-memory evidence source; optionally fails the first call to each tool with a 503."""

    def __init__(self, flaky: bool = False, broken: str | None = None) -> None:
        self.flaky, self.broken, self.failed = flaky, broken, set()

    async def list_tools(self) -> list[str]:
        return sorted(DATA)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == self.broken:
            raise RuntimeError("503 service unavailable, try again")
        if self.flaky and tool_name not in self.failed:
            self.failed.add(tool_name)
            raise RuntimeError("503 service unavailable, try again")
        domain, data = DATA[tool_name]
        return {"evidence_ref": "ev_MOCK_" + secrets.token_urlsafe(18), "domain": domain,
                "data": copy.deepcopy(data)}


def make_deps(tmp_path: Path, source: FakeSource, solver=solve_case) -> Deps:
    async def no_sleep(_seconds: float) -> None:
        return None

    @contextlib.asynccontextmanager
    async def open_gateway():
        yield ResilientGateway(source, RetryPolicy(), sleep=no_sleep)

    contracts = Contracts(ROOT / "contracts" / "schemas")
    return Deps(load_case=lambda cid: CASE if cid == CID else None, open_gateway=open_gateway,
                trace_writer=TraceWriter(tmp_path / "agui-trace.jsonl", contracts), solver=solver)


def run_input(thread: str, text: str, props: dict | None = None) -> RunAgentInput:
    return RunAgentInput(thread_id=thread, run_id="run_" + secrets.token_hex(4),
                         messages=[UserMessage(id="m1", content=text)],
                         forwarded_props=props or {})


async def collect(run: RunAgentInput, deps: Deps) -> list[dict[str, Any]]:
    encoder = EventEncoder()
    events = []
    async for event in run_agent(run, deps):
        frame = encoder.encode(event)  # what goes on the wire
        assert frame.startswith("data: ") and frame.endswith("\n\n")
        events.append(json.loads(frame[6:]))
    return events


def assert_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == EventType.RUN_STARTED
    terminals = [i for i, t in enumerate(types) if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert terminals == [len(types) - 1], "exactly one terminal event, and it is the last"
    texts: dict[str, list[str]] = {}
    tools: dict[str, list[str]] = {}
    open_steps: list[str] = []
    for e in events:
        t = e["type"]
        if t.startswith("TEXT_MESSAGE_"):
            texts.setdefault(e["messageId"], []).append(t.removeprefix("TEXT_MESSAGE_"))
        elif t.startswith("TOOL_CALL_"):
            tools.setdefault(e["toolCallId"], []).append(t.removeprefix("TOOL_CALL_"))
        elif t == "STEP_STARTED":
            open_steps.append(e["stepName"])
        elif t == "STEP_FINISHED":
            assert e["stepName"] in open_steps
            open_steps.remove(e["stepName"])
    assert not open_steps
    for seq in texts.values():
        assert seq[0] == "START" and seq[-1] == "END" and set(seq[1:-1]) == {"CONTENT"}
    for seq in tools.values():
        assert seq == ["START", "ARGS", "END", "RESULT"]


def apply_patch(doc: Any, ops: list[dict[str, Any]]) -> Any:
    for op in ops:
        *parents, last = op["path"].split("/")[1:]
        target = doc
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        if isinstance(target, list):
            index = len(target) if last == "-" else int(last)
            if op["op"] == "add":
                target.insert(index, op["value"])
            else:
                target[index] = op["value"]
        else:
            target[last] = op["value"]
    return doc


async def test_investigation_stream_ordering_and_retries(tmp_path: Path) -> None:
    events = await collect(run_input("t1", "go", {"case_id": CID}),
                           make_deps(tmp_path, FakeSource(flaky=True)))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert [r["tool"] for r in results] == ["get_order", "get_refunds", "get_payments",
                                            "get_policy"]
    assert all(r["ok"] and r["retries"] == 1 for r in results)  # each 503 retried once
    assert all(set(r) <= {"tool", "ok", "evidence_ref", "domain", "found", "retries"}
               for r in results), "no evidence data in TOOL_CALL_RESULT"


async def test_state_replays_to_done(tmp_path: Path) -> None:
    events = await collect(run_input("t1", "go", {"case_id": CID}),
                           make_deps(tmp_path, FakeSource()))
    state: Any = None
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = copy.deepcopy(e["snapshot"])
        elif e["type"] == "STATE_DELTA":
            state = apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CID
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {item["event_type"] for item in state["timeline"]} >= REQUIRED
    assert len(state["tool_calls"]) == 4
    assert (tmp_path / "agui-trace.jsonl").is_file()  # demo trace, not traces/trace.jsonl


async def test_followup_answers_from_output(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, FakeSource())
    await collect(run_input("t1", "go", {"case_id": CID}), deps)
    events = await collect(run_input("t1", "hoàn bao nhiêu?"), deps)
    assert_ordering(events)
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "56.47" in text and ORDER in text
    who = await collect(run_input("t1", "ai chịu trách nhiệm?"), deps)
    assert "platform" in "".join(e.get("delta", "") for e in who)
    other = await collect(run_input("t2", "hoàn bao nhiêu?"), deps)  # different thread
    assert "No investigation" in "".join(e.get("delta", "") for e in other)


@pytest.mark.parametrize("error", [NotImplementedError("Implement the L3A workflow"),
                                   ValueError("boom")])
async def test_solver_error_ends_with_run_error(tmp_path: Path, error: Exception) -> None:
    async def failing(case, gateway, trace):
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        await gateway.call("get_order", case_id=case["case_id"], order_id=ORDER)
        raise error

    events = await collect(run_input("t1", "go", {"case_id": CID}),
                           make_deps(tmp_path, FakeSource(), solver=failing))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert type(error).__name__ in events[-1]["message"]


async def test_gateway_outage_becomes_fallback_not_error(tmp_path: Path) -> None:
    events = await collect(run_input("t1", "go", {"case_id": CID}),
                           make_deps(tmp_path, FakeSource(broken="get_payments")))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    failed = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert failed[-1] == {"tool": "get_payments", "ok": False, "error": "transient",
                          "retries": 2}
    output = [e for e in events if e["type"] == "STATE_DELTA"][-1]["delta"][0]["value"]
    assert output["assessment"]["primary_issue"] == "insufficient_evidence"


async def test_unknown_case_is_run_error(tmp_path: Path) -> None:
    events = await collect(run_input("t1", "go", {"case_id": "../secrets"}),
                           make_deps(tmp_path, FakeSource()))
    assert [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]
