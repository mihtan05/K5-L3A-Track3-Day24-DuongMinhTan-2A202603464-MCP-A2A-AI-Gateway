"""L3A multi-agent workflow: coordinator -> specialist agents -> policy -> verifier.

Every agent gets data only through the MCP gateway; every conclusion cites the evidence_ref the
server issued. Claim text only routes the investigation, it is never trusted as a fact.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# Claim routing (keywords -> which specialist the coordinator asks first).
_ROUTES = (
    ("delivery", re.compile(r"late|promised date|never received|arrived", re.I)),
    ("payment", re.compile(r"charged twice|same charge|double charge|more than one charge|"
                           r"charged more|does not match|payment of my order", re.I)),
    ("order", re.compile(r"cancel|out of stock|unavailable|refund|never heard", re.I)),
)


def classify_claim(message: str) -> str:
    for route, pattern in _ROUTES:
        if pattern.search(message):
            return route
    return "unknown"


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "")).replace(tzinfo=None)


def _money(value: float) -> float:
    return round(value + 1e-9, 2)


class Case:
    """Shared blackboard for one case: evidence received, refs cited, trace helpers."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.cid = case["case_id"]
        self.case = case
        self.gateway = gateway
        self.trace = trace
        self.refs: list[str] = []  # refs cited in the output, in order
        self.received: set[str] = set()  # refs really returned by the gateway in this case

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, **args: str) -> tuple[dict[str, Any], str]:
        """Call a tool and record that ``agent`` consumed its evidence. GatewayError propagates:
        the CLI then writes an insufficient_evidence fallback instead of a guess."""
        evidence = await self.gateway.call(tool, case_id=self.cid, **args)
        ref = evidence["evidence_ref"]
        self.received.add(ref)
        if ref not in self.refs:
            self.refs.append(ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence["data"], ref


def _output(cid: str, issue: str, status: str, confidence: float, *, entities=None,
            causes=(), parties=(), refs=(), conflicts=(), lines=(), actions=()) -> dict[str, Any]:
    entities = entities or {}
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": issue, "case_status": status, "confidence": confidence},
        "affected_entities": {k: list(dict.fromkeys(entities.get(k, []))) for k in
                              ("order_ids", "item_ids", "seller_ids", "payment_references",
                               "shipment_ids")},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": i} for i, c in enumerate(causes, 1)],
            "responsible_parties": [{"party_type": t, "party_id": p} for t, p in parties],
        },
        "evidence_refs": list(refs),
        "data_conflicts": list(conflicts),
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(sum(a for _, a, _ in lines)),
            "refund_lines": [{"reason_code": r, "amount_brl": _money(a), "entity_id": e}
                             for r, a, e in lines],
        },
        "resolution_actions": list(dict.fromkeys(actions)),
    }


# ---------------------------------------------------------------- policy agent

async def policy_agent(c: Case, topic: str, decision: str) -> dict[str, Any]:
    c.assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    data, ref = await c.fetch("policy-agent", "get_policy", topic=topic)
    c.trace.emit(case_id=c.cid, event_type="policy_decided", actor="policy-agent",
                 decision_code=decision, evidence_refs=[ref])
    c.handoff("policy-agent", decision)
    return data


# ---------------------------------------------------------------- specialist agents

def _captured(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for p in payments if p.get("status") == "captured"]


async def refund_agent(c: Case, order_id: str) -> dict[str, Any] | None:
    """Canceled/unavailable order: is there a refund already in progress or failed?"""
    c.assign("refund-agent", "CHECK_REFUNDS")
    evidence = await c.gateway.call("get_refunds", case_id=c.cid, order_id=order_id)
    c.received.add(evidence["evidence_ref"])
    refunds = evidence["data"].get("refunds") or []
    if not refunds:
        c.handoff("refund-agent", "NO_REFUND_RECORD")
        return None  # nothing to cite: the order + payment evidence decides
    c.refs.append(evidence["evidence_ref"])
    c.trace.emit(case_id=c.cid, event_type="tool_result_consumed", actor="refund-agent",
                 tool_name="get_refunds", evidence_refs=[evidence["evidence_ref"]])
    refund = refunds[-1]
    entities = {"order_ids": [order_id], "payment_references": [refund["payment_reference"]]}
    if refund["status"] == "failed":
        c.handoff("refund-agent", "REFUND_FAILED")
        await policy_agent(c, "refund_sla", "REISSUE_FAILED_REFUND")
        return _output(
            c.cid, "refund_failed", "action_required", 0.9, entities=entities,
            causes=["REFUND_FAILED_" + refund.get("failure_reason", "unknown").upper()],
            parties=[("payment_provider", None)], refs=c.refs,
            lines=[("REISSUE_FAILED_REFUND", refund["amount"], refund["refund_id"])],
            actions=["REISSUE_REFUND"])
    within_sla = _ts(c.case["received_at"]) <= _ts(refund["expected_by"])
    c.handoff("refund-agent", "REFUND_PENDING_WITHIN_SLA" if within_sla else "REFUND_PENDING_LATE")
    await policy_agent(c, "refund_sla", "PENDING_WITHIN_SLA" if within_sla else "PENDING_PAST_SLA")
    if within_sla:
        return _output(c.cid, "refund_pending", "no_action", 0.9, entities=entities,
                       causes=["REFUND_IN_PROGRESS"], parties=[("platform", None)], refs=c.refs,
                       actions=["INFORM_CUSTOMER_REFUND_ETA"])
    return _output(c.cid, "refund_pending", "needs_investigation", 0.5, entities=entities,
                   causes=["REFUND_PAST_SLA"], parties=[("payment_provider", None)],
                   refs=c.refs, actions=["ESCALATE_TO_MANUAL_REVIEW"])


async def payment_agent(c: Case, order_id: str) -> list[dict[str, Any]]:
    c.assign("payment-agent", "CHECK_PAYMENTS")
    data, _ = await c.fetch("payment-agent", "get_payments", order_id=order_id)
    captured = _captured(data.get("payments") or [])
    c.handoff("payment-agent", f"CAPTURES_{len(captured)}")
    return captured


async def items_agent(c: Case, order_id: str) -> list[dict[str, Any]]:
    c.assign("order-agent", "LOOKUP_ITEMS")
    data, _ = await c.fetch("order-agent", "get_order_items", order_id=order_id)
    items = data.get("items") or []
    c.handoff("order-agent", f"ITEMS_{len(items)}")
    return items


def _item_entities(order_id: str, items: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {"order_ids": [order_id], "item_ids": [i["item_id"] for i in items],
            "seller_ids": [i["seller_id"] for i in items]}


async def solve_order_status(c: Case, order: dict[str, Any], order_id: str) -> dict[str, Any]:
    """canceled_order_paid / unavailable_order_paid, or the refund already in flight."""
    status = order["order_status"]
    in_flight = await refund_agent(c, order_id)
    if in_flight is not None:
        return in_flight
    issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
    items = await items_agent(c, order_id) if issue == "unavailable_order_paid" else []
    captured = await payment_agent(c, order_id)
    paid = _money(sum(p["payment_value"] for p in captured))
    if paid <= 0:
        return _output(c.cid, "unsupported_claim", "no_action", 0.7,
                       entities={"order_ids": [order_id]}, causes=["NO_CAPTURED_PAYMENT"],
                       parties=[("customer", None)], refs=c.refs, actions=["EXPLAIN_TO_CUSTOMER"])
    await policy_agent(c, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    entities = _item_entities(order_id, items)
    entities["payment_references"] = [p["payment_reference"] for p in captured]
    cause = ("ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled"
             else "ITEM_UNAVAILABLE_AFTER_CAPTURE")
    return _output(c.cid, issue, "action_required", 0.9, entities=entities, causes=[cause],
                   parties=[("platform", None)], refs=c.refs,
                   lines=[("FULL_REFUND_" + status.upper(), paid, order_id)],
                   actions=["REFUND_FULL_AMOUNT"])


async def solve_payment(c: Case, order_id: str) -> dict[str, Any]:
    captured = await payment_agent(c, order_id)
    items = await items_agent(c, order_id)
    expected = _money(sum(i["price"] + i["freight_value"] for i in items))
    paid = _money(sum(p["payment_value"] for p in captured))
    entities = _item_entities(order_id, items)
    entities["payment_references"] = [p["payment_reference"] for p in captured]

    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates = []
    for p in sorted(captured, key=lambda p: p.get("payment_sequential", 0)):
        key = (p["authorization_id"], _money(p["payment_value"]))
        if key in seen:
            duplicates.append(p)
        else:
            seen[key] = p
    if duplicates:
        await policy_agent(c, "payments", "REFUND_DUPLICATE_CAPTURE")
        return _output(c.cid, "duplicate_charge", "action_required", 0.9, entities=entities,
                       causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"],
                       parties=[("payment_provider", None)], refs=c.refs,
                       lines=[("DUPLICATE_CAPTURE", p["payment_value"], p["payment_reference"])
                              for p in duplicates],
                       actions=["REFUND_DUPLICATE_CAPTURE"])
    if paid > expected + 0.01:
        await policy_agent(c, "payments", "REFUND_OVERCHARGE_DIFFERENCE")
        entity = captured[0]["payment_reference"] if len(captured) == 1 else order_id
        return _output(c.cid, "payment_mismatch", "action_required", 0.9, entities=entities,
                       causes=["CAPTURED_ABOVE_ORDER_TOTAL"], parties=[("platform", None)],
                       refs=c.refs, lines=[("OVERCHARGE_DIFFERENCE", paid - expected, entity)],
                       actions=["REFUND_OVERCHARGE"])
    if len(captured) > 1 and abs(paid - expected) <= 0.01:
        await policy_agent(c, "payments", "SPLIT_PAYMENT_VALID")
        return _output(c.cid, "valid_split_payment", "no_action", 0.9, entities=entities,
                       causes=["VALID_SPLIT_PAYMENT"], parties=[("customer", None)],
                       refs=c.refs, actions=["EXPLAIN_SPLIT_PAYMENT"])
    await policy_agent(c, "payments", "PAYMENT_MATCHES_ORDER")
    return _output(c.cid, "unsupported_claim", "no_action", 0.75, entities=entities,
                   causes=["PAYMENT_MATCHES_ORDER_TOTAL"], parties=[("customer", None)],
                   refs=c.refs, actions=["EXPLAIN_TO_CUSTOMER"])


async def solve_delivery(c: Case, order: dict[str, Any], order_id: str) -> dict[str, Any]:
    items = await items_agent(c, order_id)
    c.assign("shipment-agent", "CHECK_SHIPMENT")
    shipment, _ = await c.fetch("shipment-agent", "get_shipment", order_id=order_id)
    entities = _item_entities(order_id, items)
    if not shipment.get("found", True) or not shipment.get("delivered_at"):
        c.handoff("shipment-agent", "NO_DELIVERY_RECORD")
        return _output(c.cid, "insufficient_evidence", "needs_investigation", 0.3,
                       entities=entities, causes=["NO_DELIVERY_RECORD"],
                       parties=[("unknown", None)], refs=c.refs,
                       actions=["ESCALATE_TO_MANUAL_REVIEW"])
    entities["shipment_ids"] = [shipment["shipment_id"]]

    conflicts = []
    order_delivered = order.get("order_delivered_customer_date")
    if order_delivered and order_delivered != shipment["delivered_at"]:
        await policy_agent(c, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE")
        conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})

    estimated = shipment.get("estimated_delivery_date") or order["order_estimated_delivery_date"]
    late = _ts(shipment["delivered_at"]).date() > _ts(estimated).date()
    if not late:
        c.handoff("shipment-agent", "DELIVERED_ON_TIME")
        await policy_agent(c, "late_delivery", "NOT_LATE")
        return _output(c.cid, "unsupported_claim", "no_action", 0.8, entities=entities,
                       causes=["DELIVERED_ON_TIME"], parties=[("customer", None)], refs=c.refs,
                       conflicts=conflicts, actions=["EXPLAIN_TO_CUSTOMER"])

    latest_limit = max((_ts(i["shipping_limit_date"]) for i in items), default=None)
    handed = _ts(shipment["handed_to_carrier_at"])
    seller_late = latest_limit is not None and handed > latest_limit
    c.handoff("shipment-agent", "LATE_SELLER_HANDOVER" if seller_late else "LATE_IN_TRANSIT")
    await policy_agent(c, "late_delivery", "REFUND_FREIGHT")
    freight = sum(i["freight_value"] for i in items)
    if seller_late:
        issue, cause = "late_delivery_seller", "SELLER_LATE_HANDOVER"
        parties = [("seller", s) for s in dict.fromkeys(i["seller_id"] for i in items)]
    else:
        issue, cause = "late_delivery_logistics", "CARRIER_TRANSIT_DELAY"
        parties = [("logistics_provider", shipment.get("carrier_id"))]
    return _output(c.cid, issue, "action_required", 0.9, entities=entities, causes=[cause],
                   parties=parties, refs=c.refs, conflicts=conflicts,
                   lines=[("LATE_DELIVERY_FREIGHT", freight, order_id)],
                   actions=["REFUND_FREIGHT"])


# ---------------------------------------------------------------- verifier

def verify(c: Case, out: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Cross-check the draft; on failure downgrade instead of 'fixing' the answer."""
    fin = out["financial_resolution"]
    status = out["assessment"]["case_status"]
    problems = []
    if abs(sum(line["amount_brl"] for line in fin["refund_lines"])
           - fin["recommended_refund_brl"]) > 0.005:
        problems.append("REFUND_SUM_MISMATCH")
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_MISSING")
    if not out["evidence_refs"] or not set(out["evidence_refs"]) <= c.received:
        problems.append("UNVERIFIED_EVIDENCE")
    if out["assessment"]["primary_issue"] == "insufficient_evidence" and (
            fin["recommended_refund_brl"] > 0 or out["assessment"]["confidence"] > 0.5):
        problems.append("INSUFFICIENT_WITH_CLAIM")
    if not problems:
        return "PASS", out
    downgraded = _output(c.cid, "insufficient_evidence", "needs_investigation", 0.2,
                         causes=problems[:5], parties=[("unknown", None)],
                         refs=[r for r in out["evidence_refs"] if r in c.received],
                         actions=["ESCALATE_TO_MANUAL_REVIEW"])
    return "DOWNGRADED_" + problems[0], downgraded


# ---------------------------------------------------------------- coordinator

async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    c = Case(case, gateway, trace)
    route = classify_claim(case.get("customer_message", ""))
    order_ids = case.get("referenced_order_ids") or []

    if not order_ids:
        c.assign("verifier", "NO_ORDER_REFERENCE")
        out = _output(c.cid, "insufficient_evidence", "needs_investigation", 0.2,
                      causes=["NO_ORDER_REFERENCE"], parties=[("unknown", None)],
                      actions=["REQUEST_ORDER_ID"])
        trace.emit(case_id=c.cid, event_type="verification_completed", actor="verifier",
                   decision_code="NO_EVIDENCE_AVAILABLE")
        return out
    order_id = order_ids[0]

    c.assign("order-agent", "LOOKUP_ORDER")
    order, order_ref = await c.fetch("order-agent", "get_order", order_id=order_id)
    if not order.get("found", True):
        c.handoff("order-agent", "ORDER_NOT_FOUND")
        out = _output(c.cid, "insufficient_evidence", "needs_investigation", 0.3,
                      causes=["ORDER_NOT_FOUND"], parties=[("unknown", None)], refs=c.refs,
                      actions=["REQUEST_CORRECT_ORDER_ID"])
    else:
        c.handoff("order-agent", f"ORDER_{order['order_status'].upper()}")
        if order["order_status"] in ("canceled", "unavailable"):
            out = await solve_order_status(c, order, order_id)
        elif route == "payment":
            out = await solve_payment(c, order_id)
        elif route == "delivery":
            out = await solve_delivery(c, order, order_id)
        else:  # claim does not say: payment first, then delivery
            out = await solve_payment(c, order_id)
            if out["assessment"]["primary_issue"] == "unsupported_claim":
                c.refs[:] = [order_ref]  # cite only what the delivery conclusion uses
                out = await solve_delivery(c, order, order_id)

    c.trace.emit(case_id=c.cid, event_type="task_assigned", actor="coordinator",
                 target="verifier", decision_code="VERIFY_DRAFT")
    decision, out = verify(c, out)
    trace.emit(case_id=c.cid, event_type="verification_completed", actor="verifier",
               decision_code=decision, evidence_refs=out["evidence_refs"] or None)
    return out
