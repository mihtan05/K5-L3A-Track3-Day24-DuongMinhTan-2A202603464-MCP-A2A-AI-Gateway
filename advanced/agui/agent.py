"""AG-UI agent around the unchanged ``solve_case``.

``ObservingGateway`` and ``ObservingTrace`` wrap the real gateway and trace writer and push AG-UI
events into a queue while ``solve_case`` runs in its own task; ``run_agent`` drains the queue as
an event stream. Follow-up chat questions are answered by rules, only from the stored output.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.cases import CASE_ID_PATTERN
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import GatewayError, ToolOutcome, idempotency_key
from student_agent.trace import TraceWriter

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
CASE_IN_TEXT = re.compile(r"\b[A-Z0-9][A-Z0-9_-]{2,63}_\d{3}\b")
_DONE = object()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ObservingGateway:
    """Same call()/try_call() interface as ResilientGateway; streams TOOL_CALL_* events.

    TOOL_CALL_RESULT carries a summary only (evidence_ref, domain, found, attempts), never the
    evidence data itself."""

    def __init__(self, inner: Any, queue: asyncio.Queue) -> None:
        self._inner = inner
        self._queue = queue

    def __getattr__(self, name: str) -> Any:  # stats, forget_case, list_tools...
        return getattr(self._inner, name)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = _id("tc")
        put = self._queue.put_nowait
        put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        put(ToolCallArgsEvent(tool_call_id=call_id,
                              delta=json.dumps({"case_id": case_id, **arguments})))
        put(ToolCallEndEvent(tool_call_id=call_id))
        stats = getattr(self._inner, "stats", None)
        retries_before = stats.retries if stats else 0
        summary: dict[str, Any] = {"tool": tool_name}
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
            summary.update(ok=True, evidence_ref=evidence["evidence_ref"],
                           domain=evidence.get("domain"),
                           found=evidence.get("data", {}).get("found", True))
            return evidence
        except GatewayError as exc:
            summary.update(ok=False, error=exc.kind.value)
            raise
        finally:
            # shortcut: retries are read from shared stats, exact only because solve_case
            # calls tools one at a time; concurrent calls would need per-call counting.
            summary["retries"] = (stats.retries if stats else 0) - retries_before
            put(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                    content=json.dumps(summary), role="tool"))
            put(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-", "value": summary}]))

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, arguments)
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, evidence, None, None, key)


class ObservingTrace:
    """Writes the trace as usual (to a demo-only file) and streams STEP_* + STATE_DELTA."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue) -> None:
        self._inner = inner
        self._queue = queue
        self._open: dict[str, list[str]] = {}  # agent -> open step names
        self._n = 0

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        put = self._queue.put_nowait
        kind, actor, target = event["event_type"], event["actor"], event.get("target")
        if kind == "task_assigned" and target:
            self._n += 1
            name = f"{target}#{self._n}:{event.get('decision_code', '')}"
            self._open.setdefault(target, []).append(name)
            put(StepStartedEvent(step_name=name))
        elif kind in ("handoff", "verification_completed") and self._open.get(actor):
            put(StepFinishedEvent(step_name=self._open[actor].pop()))
        item = {k: event.get(k) for k in ("occurred_at", "actor", "event_type", "target",
                                          "decision_code", "tool_name")}
        item["evidence_refs"] = len(event.get("evidence_refs") or [])
        put(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": item}]))
        return event

    def close_open_steps(self) -> None:
        for names in self._open.values():
            while names:
                self._queue.put_nowait(StepFinishedEvent(step_name=names.pop()))


def summarize(out: dict[str, Any]) -> str:
    a, fin = out["assessment"], out["financial_resolution"]
    parties = ", ".join(p["party_type"] for p in out["root_cause_analysis"]["responsible_parties"])
    return (f"{out['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Refund {fin['recommended_refund_brl']} BRL. "
            f"Responsible: {parties or 'none'}. Evidence refs: {len(out['evidence_refs'])}.")


def answer(question: str, out: dict[str, Any] | None) -> str:
    """Rule-based follow-up answers, strictly from the output already produced."""
    if out is None:
        return "No investigation in this thread yet. Send a case id such as L3A_MOCK_022."
    q = question.lower()
    fin = out["financial_resolution"]
    if re.search(r"refund|bao nhiêu|hoàn|amount|money", q):
        lines = "; ".join(f"{line['reason_code']} {line['amount_brl']} BRL → {line['entity_id']}"
                          for line in fin["refund_lines"]) or "no refund lines"
        return f"Recommended refund: {fin['recommended_refund_brl']} BRL ({lines})."
    if re.search(r"responsib|ai chịu|who|blame|chịu trách nhiệm", q):
        parties = ", ".join(f"{p['party_type']}" + (f" {p['party_id']}" if p["party_id"] else "")
                            for p in out["root_cause_analysis"]["responsible_parties"])
        return f"Responsible: {parties or 'none'}."
    if re.search(r"evidence|bằng chứng|ref|proof", q):
        return f"{len(out['evidence_refs'])} evidence refs: " + ", ".join(out["evidence_refs"])
    if re.search(r"conflict|xung đột", q):
        conflicts = out["data_conflicts"]
        return ("No data conflicts." if not conflicts else "; ".join(
            f"{c['field']}: {' vs '.join(c['sources'])} → {c['selected_source']}"
            for c in conflicts))
    if re.search(r"action|làm gì|next", q):
        return "Actions: " + (", ".join(out["resolution_actions"]) or "none") + "."
    return summarize(out)


@dataclass
class Deps:
    """What a run needs; tests inject fakes, the web app injects the MCP connection."""

    load_case: Callable[[str], dict[str, Any] | None]
    open_gateway: Callable[[], Any]  # async context manager yielding a ResilientGateway
    trace_writer: TraceWriter
    solver: Solver
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)  # thread_id -> output


def _last_user_text(run: RunAgentInput) -> str:
    for message in reversed(run.messages):
        if getattr(message, "role", None) == "user":
            return message.content if isinstance(message.content, str) else ""
    return ""


def _text(message: str) -> list[BaseEvent]:
    mid = _id("msg")
    return [TextMessageStartEvent(message_id=mid, role="assistant"),
            TextMessageContentEvent(message_id=mid, delta=message),
            TextMessageEndEvent(message_id=mid)]


async def run_agent(run: RunAgentInput, deps: Deps) -> AsyncIterator[BaseEvent]:
    yield RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id)
    props = run.forwarded_props if isinstance(run.forwarded_props, dict) else {}
    text = _last_user_text(run)
    match = CASE_IN_TEXT.search(text)
    case_id = props.get("case_id") or (match.group(0) if match else None)

    if not case_id:  # follow-up chat in this thread
        for event in _text(answer(text, deps.outputs.get(run.thread_id))):
            yield event
        yield RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id)
        return

    case = deps.load_case(case_id) if CASE_ID_PATTERN.fullmatch(case_id) else None
    if case is None:
        yield RunErrorEvent(message=f"unknown case_id {case_id!r}", code="UNKNOWN_CASE")
        return
    yield StateSnapshotEvent(snapshot={"case_id": case_id, "status": "running",
                                       "timeline": [], "tool_calls": [], "output": None})
    queue: asyncio.Queue = asyncio.Queue()
    trace = ObservingTrace(deps.trace_writer, queue)

    async def investigate() -> dict[str, Any]:
        async with deps.open_gateway() as resilient:
            gateway = ObservingGateway(resilient, queue)
            trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
            try:
                out = await deps.solver(case, gateway, trace)
            except GatewayError as exc:  # same contract as the CLI: no guessed answer
                out = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
            finally:
                resilient.forget_case(case_id)
            trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
            return out

    task = asyncio.create_task(investigate())
    task.add_done_callback(lambda _t: queue.put_nowait(_DONE))
    try:
        while (event := await queue.get()) is not _DONE:
            yield event
        while not queue.empty():  # anything queued after the done marker
            event = queue.get_nowait()
            if event is not _DONE:
                yield event
        out = task.result()
    except asyncio.CancelledError:  # client went away: stop the investigation too
        task.cancel()
        raise
    except Exception as exc:  # noqa: BLE001 - any solver failure becomes RUN_ERROR
        trace.close_open_steps()
        while not queue.empty():
            event = queue.get_nowait()
            if event is not _DONE:
                yield event
        yield RunErrorEvent(message=f"solve_case failed: {type(exc).__name__}: {exc}",
                            code="SOLVER_ERROR")
        return
    trace.close_open_steps()
    while not queue.empty():
        yield queue.get_nowait()
    deps.outputs[run.thread_id] = out
    yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": out},
                                 {"op": "replace", "path": "/status", "value": "done"}])
    for event in _text(summarize(out)):
        yield event
    yield RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id)


def load_case_from(root: Path) -> Callable[[str], dict[str, Any] | None]:
    def load(case_id: str) -> dict[str, Any] | None:
        path = root / "inputs" / f"{case_id}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    return load
