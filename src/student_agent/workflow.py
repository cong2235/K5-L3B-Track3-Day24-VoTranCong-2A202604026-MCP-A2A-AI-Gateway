"""L3A multi-agent workflow: coordinator + specialist agents + verifier.

Data only comes from the MCP gateway. The customer message is a *hint* (claim), never a fact:
every conclusion is derived from evidence and the rules returned by ``get_policy``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter

ORDER, PAYMENT, SHIPMENT, REFUND, POLICY, VERIFIER = (
    "order-agent", "payment-agent", "shipment-agent", "refund-agent", "policy-agent", "verifier",
)
# Tools each agent may call (least privilege). Enforced in ``Case.fetch``.
ALLOWED_TOOLS = {
    ORDER: {"get_order", "get_order_items"},
    PAYMENT: {"get_payments"},
    SHIPMENT: {"get_shipment"},
    REFUND: {"get_refunds"},
    POLICY: {"get_policy"},
}
# Policy topics to read for each primary issue.
POLICY_TOPIC = {
    "canceled_order_paid": "refund", "unavailable_order_paid": "refund",
    "late_delivery_seller": "late_delivery", "late_delivery_logistics": "late_delivery",
    "valid_split_payment": "payments", "payment_mismatch": "payments",
    "duplicate_charge": "payments", "refund_pending": "refund_sla",
    "refund_failed": "refund_sla",
}


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace(" ", "T")[:19])


def _day(value: str | None) -> str:
    return (value or "")[:10]


def _money(value: float) -> float:
    return round(value + 1e-9, 2)


def _claim_hint(message: str) -> str:
    """Cheap, rule-based reading of the complaint: 'payment' | 'delivery' | 'refund' | 'other'."""
    text = message.lower()
    if re.search(r"late|promised date|never received|arrived|shipping", text):
        return "delivery"
    if re.search(r"refund", text) and re.search(r"cancel", text):
        return "refund"
    if re.search(r"charg|payment|amount|twice|paid", text):
        return "payment"
    return "other"


@dataclass
class Decision:
    issue: str
    status: str
    confidence: float
    cause: str
    parties: list[dict[str, Any]]
    lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    ref_keys: list[str] = field(default_factory=list)  # which fetched evidence supports it


class Case:
    """Per-case context: gateway access with trace + evidence bookkeeping."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case = case
        self.cid = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.evidence: dict[str, dict[str, Any]] = {}  # key -> evidence
        self.errors: list[str] = []

    def emit(self, event_type: str, actor: str, **kw: Any) -> None:
        self.trace.emit(case_id=self.cid, event_type=event_type, actor=actor, **kw)

    def assign(self, agent: str, code: str) -> None:
        self.emit("task_assigned", "coordinator", target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str] | None = None) -> None:
        self.emit("handoff", agent, target="coordinator", decision_code=code,
                  evidence_refs=refs or None)

    async def fetch(
        self, agent: str, tool: str, key: str | None = None, **args: str
    ) -> dict | None:
        """Call one tool as ``agent``; trace consumption; None when the source stays down."""
        if tool not in ALLOWED_TOOLS[agent]:
            raise PermissionError(f"{agent} may not call {tool}")
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **args)
        if not outcome.ok or outcome.evidence is None:
            self.errors.append(f"{tool}:{outcome.error_kind}")
            return None
        ev = outcome.evidence
        self.evidence[key or tool] = ev
        self.emit("tool_result_consumed", agent, tool_name=tool,
                  evidence_refs=[ev["evidence_ref"]])
        return ev

    def ref(self, key: str) -> str | None:
        ev = self.evidence.get(key)
        return ev["evidence_ref"] if ev else None


# --------------------------------------------------------------------------- specialists
async def order_agent(ctx: Case, order_id: str) -> dict[str, Any]:
    ctx.assign(ORDER, "LOOKUP_ORDER")
    order = await ctx.fetch(ORDER, "get_order", order_id=order_id)
    items = await ctx.fetch(ORDER, "get_order_items", order_id=order_id)
    found = bool(order and order["data"].get("found", True))
    ctx.handoff(ORDER, "ORDER_FOUND" if found else "ORDER_NOT_FOUND",
                [r for r in (ctx.ref("get_order"), ctx.ref("get_order_items")) if r])
    return {"found": found, "order": order["data"] if order else None,
            "items": (items["data"].get("items") or []) if items else None}


async def payment_agent(ctx: Case, order_id: str) -> dict[str, Any]:
    ctx.assign(PAYMENT, "CHECK_PAYMENTS")
    ev = await ctx.fetch(PAYMENT, "get_payments", order_id=order_id)
    pays = (ev["data"].get("payments") or []) if ev else None
    ctx.handoff(PAYMENT, "PAYMENTS_UNAVAILABLE" if ev is None else f"PAYMENTS_{len(pays)}",
                [ctx.ref("get_payments")] if ev else None)
    return {"payments": pays}


async def shipment_agent(ctx: Case, order_id: str) -> dict[str, Any]:
    ctx.assign(SHIPMENT, "CHECK_SHIPMENT")
    ev = await ctx.fetch(SHIPMENT, "get_shipment", order_id=order_id)
    data = ev["data"] if ev else None
    found = bool(data and data.get("found", True))
    ctx.handoff(SHIPMENT, "SHIPMENT_UNAVAILABLE" if ev is None else
                ("SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND"),
                [ctx.ref("get_shipment")] if ev else None)
    return {"queried": ev is not None, "shipment": data if found else None}


async def refund_agent(ctx: Case, order_id: str) -> dict[str, Any]:
    ctx.assign(REFUND, "CHECK_REFUNDS")
    ev = await ctx.fetch(REFUND, "get_refunds", order_id=order_id)
    refunds = (ev["data"].get("refunds") or []) if ev else None
    ctx.handoff(REFUND, "REFUNDS_UNAVAILABLE" if ev is None else f"REFUNDS_{len(refunds)}",
                [ctx.ref("get_refunds")] if ev else None)
    return {"refunds": refunds}


# --------------------------------------------------------------------------- reasoning
def _late_check(facts: dict[str, Any]) -> tuple[bool, str, list[dict[str, Any]]]:
    """Is the delivery late (calendar day)? Shipment is authoritative (policy data_sources)."""
    order, ship = facts["order"], facts["shipment"]
    order_day = _day(order.get("order_delivered_customer_date"))
    est = _day(order.get("order_estimated_delivery_date"))
    conflicts: list[dict[str, Any]] = []
    delivered = order_day
    if ship:
        ship_day = _day(ship.get("delivered_at"))
        est = _day(ship.get("estimated_delivery_date")) or est
        if ship_day != order_day:
            conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                              "selected_source": "shipment",
                              "resolution_code": "SHIPMENT_TRACKING_AUTHORITATIVE"})
        delivered = ship_day
    return bool(delivered and est and delivered > est), delivered, conflicts


def decide(facts: dict[str, Any], hint: str, received_at: str) -> Decision:
    order, items, pays = facts["order"], facts["items"], facts["payments"]
    refunds, ship = facts["refunds"], facts["shipment"]
    order_id = order["order_id"]
    status = order.get("order_status")
    captured = [p for p in pays if p.get("status") == "captured"]
    paid = _money(sum(p["payment_value"] for p in captured))
    goods = _money(sum(i["price"] for i in items))
    freight = _money(sum(i["freight_value"] for i in items))
    seller_ids = sorted({i["seller_id"] for i in items})
    seller_party = [{"party_type": "seller", "party_id": s} for s in seller_ids]

    def line(code: str, amount: float, entity: str | None) -> list[dict[str, Any]]:
        return [{"reason_code": code, "amount_brl": _money(amount), "entity_id": entity}]

    # 1. unavailable / canceled orders: refund state decides
    if status == "unavailable":
        return Decision("unavailable_order_paid", "action_required", 0.95, "ITEM_UNAVAILABLE",
                        seller_party or [{"party_type": "platform", "party_id": None}],
                        line("UNAVAILABLE_ORDER_REFUND", paid, order_id),
                        ["REFUND_FULL_CAPTURED_AMOUNT"],
                        ref_keys=["get_order", "get_order_items", "get_payments", "policy"])
    if status == "canceled":
        if refunds:
            rf = refunds[-1]
            if rf["status"] == "failed":
                return Decision("refund_failed", "action_required", 0.95,
                                "REFUND_FAILED_AT_PROVIDER",
                                [{"party_type": "payment_provider", "party_id": None}],
                                line("REFUND_REISSUE", rf["amount"], rf["refund_id"]),
                                ["REISSUE_REFUND"],
                                ref_keys=["get_order", "get_payments", "get_refunds", "policy"])
            if rf["status"] == "pending":
                expected = _dt(rf.get("expected_by"))
                within = bool(expected and _dt(received_at) <= expected)
                return Decision("refund_pending", "no_action" if within else "needs_investigation",
                                0.9 if within else 0.6, "REFUND_IN_PROCESSING",
                                [{"party_type": "payment_provider", "party_id": None}],
                                actions=["INFORM_CUSTOMER_EXPECTED_DATE"] if within
                                else ["ESCALATE_TO_MANUAL_REVIEW"],
                                ref_keys=["get_order", "get_payments", "get_refunds", "policy"])
            return Decision("insufficient_evidence", "needs_investigation", 0.3,
                            "UNKNOWN_REFUND_STATUS", [{"party_type": "unknown", "party_id": None}],
                            actions=["ESCALATE_TO_MANUAL_REVIEW"])
        return Decision("canceled_order_paid", "action_required", 0.95, "CANCELED_ORDER_CAPTURED",
                        [{"party_type": "platform", "party_id": None}],
                        line("CANCELED_ORDER_REFUND", paid, order_id),
                        ["REFUND_FULL_CAPTURED_AMOUNT"],
                        ref_keys=["get_order", "get_payments", "get_refunds", "policy"])

    # 2. payment anomalies and delivery, ordered by what the customer complains about
    def payment_state() -> Decision | None:
        pay_keys = ["get_order", "get_order_items", "get_payments", "policy"]
        seen: dict[tuple[str, float], dict[str, Any]] = {}
        for p in captured:
            k = (p["authorization_id"], p["payment_value"])
            if k in seen:
                return Decision("duplicate_charge", "action_required", 0.95,
                                "DUPLICATE_CAPTURE", [{"party_type": "payment_provider",
                                                       "party_id": None}],
                                line("DUPLICATE_CAPTURE_REFUND", p["payment_value"],
                                     p["payment_reference"]),
                                ["REFUND_DUPLICATE_CAPTURE"], ref_keys=pay_keys)
            seen[k] = p
        if paid > _money(goods + freight):
            return Decision("payment_mismatch", "action_required", 0.9, "OVERCHARGED_PAYMENT",
                            [{"party_type": "payment_provider", "party_id": None}],
                            line("OVERCHARGE_REFUND", paid - goods - freight,
                                 captured[-1]["payment_reference"]),
                            ["REFUND_OVERCHARGE_DIFFERENCE"], ref_keys=pay_keys)
        if len(captured) > 1 and paid == _money(goods + freight):
            return Decision("valid_split_payment", "no_action", 0.9, "VALID_SPLIT_PAYMENT",
                            [{"party_type": "customer", "party_id": None}],
                            actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], ref_keys=pay_keys)
        return None

    def delivery_state() -> Decision | None:
        if ship is None and not facts["shipment_queried"]:
            return None
        late, _, conflicts = _late_check(facts)
        if not late:
            return None
        handed = _dt((ship or {}).get("handed_to_carrier_at")
                     or order.get("order_delivered_carrier_date"))
        limit = max((_dt(i["shipping_limit_date"]) for i in items), default=None)
        seller_fault = bool(handed and limit and handed > limit)
        keys = ["get_order", "get_order_items", "get_shipment", "policy"]
        if seller_fault:
            return Decision("late_delivery_seller", "action_required", 0.9, "SELLER_LATE_HANDOFF",
                            seller_party or [{"party_type": "seller", "party_id": None}],
                            line("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id),
                            ["REFUND_FREIGHT"], conflicts, keys)
        carrier = (ship or {}).get("carrier_id")
        return Decision("late_delivery_logistics", "action_required", 0.9, "CARRIER_LATE_DELIVERY",
                        [{"party_type": "logistics_provider", "party_id": carrier}],
                        line("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id),
                        ["REFUND_FREIGHT"], conflicts, keys)

    order_of_checks = ((delivery_state, payment_state) if hint == "delivery"
                       else (payment_state, delivery_state))
    for check in order_of_checks:
        result = check()
        if result:
            return result

    # 3. evidence exists and contradicts the claim
    conflicts = _late_check(facts)[2] if (ship or facts["shipment_queried"]) else []
    keys = (["get_order", "get_order_items", "get_payments", "policy"] if hint == "payment"
            else ["get_order", "get_shipment", "policy"])
    return Decision("unsupported_claim", "no_action", 0.85, "CLAIM_CONTRADICTED_BY_EVIDENCE",
                    [{"party_type": "customer", "party_id": None}],
                    actions=["REPLY_CLAIM_NOT_SUPPORTED"], conflicts=conflicts, ref_keys=keys)


def _policy_topics(issue: str, conflicts: list, hint: str) -> list[str]:
    topics = []
    if issue in POLICY_TOPIC:
        topics.append(POLICY_TOPIC[issue])
    elif issue == "unsupported_claim":
        topics.append("payments" if hint == "payment" else "late_delivery")
    if conflicts:
        topics.append("data_sources")
    return topics


# --------------------------------------------------------------------------- verifier
def verify(out: dict[str, Any], ctx: Case) -> tuple[dict[str, Any], str]:
    """Cross-check the draft. Failing checks downgrade the conclusion (never 'fix' numbers)."""
    problems: list[str] = []
    fin, asm = out["financial_resolution"], out["assessment"]
    line_total = _money(sum(ln["amount_brl"] for ln in fin["refund_lines"]))
    if line_total != _money(fin["recommended_refund_brl"]):
        problems.append("REFUND_TOTAL_MISMATCH")
    if asm["case_status"] == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if asm["case_status"] == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    known = {ev["evidence_ref"] for ev in ctx.evidence.values()}
    if not set(out["evidence_refs"]) <= known:
        problems.append("UNKNOWN_EVIDENCE_REF")
    if not 0 <= asm["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    if asm["primary_issue"] == "insufficient_evidence" and (
            asm["confidence"] > 0.5 or fin["recommended_refund_brl"] > 0):
        problems.append("INSUFFICIENT_BUT_CONFIDENT")
    if out["affected_entities"]["order_ids"] != list(ctx.case["referenced_order_ids"][:1]):
        problems.append("ENTITY_OUT_OF_SCOPE")
    if not problems:
        return out, "PASS"
    out["assessment"] = {**asm, "case_status": "needs_investigation",
                         "confidence": min(asm["confidence"], 0.3)}
    out["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
    if problems[0] in {"REFUND_TOTAL_MISMATCH", "NO_ACTION_WITH_REFUND"}:
        out["financial_resolution"] = {"currency": "BRL", "recommended_refund_brl": 0,
                                       "refund_lines": []}
    return out, "DOWNGRADED_" + problems[0]


# --------------------------------------------------------------------------- coordinator
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = Case(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    hint = _claim_hint(case.get("customer_message", ""))
    ctx.emit("policy_decided", "coordinator", decision_code=f"CLAIM_HINT_{hint.upper()}")

    if not order_ids:  # nothing to look up: say so, do not guess an order
        out = insufficient_evidence_output(ctx.cid, reason="NO_ORDER_REFERENCED")
        ctx.emit("verification_completed", VERIFIER, decision_code="DOWNGRADED_NO_ORDER")
        return out
    order_id = order_ids[0]

    o = await order_agent(ctx, order_id)
    p = await payment_agent(ctx, order_id)
    s = await shipment_agent(ctx, order_id)
    r = await refund_agent(ctx, order_id)

    def degrade(reason: str) -> dict[str, Any]:
        refs = [ev["evidence_ref"] for ev in ctx.evidence.values()]
        out = insufficient_evidence_output(ctx.cid, reason=reason, evidence_refs=refs)
        out["affected_entities"]["order_ids"] = [order_id]
        ctx.emit("verification_completed", VERIFIER, decision_code="DOWNGRADED_" + reason[:60],
                 evidence_refs=refs[:30] or None)
        return out

    if ctx.errors:  # a source stayed down: degrade, keep the evidence we did receive
        return degrade("SOURCE_UNREACHABLE")

    if not o["found"]:  # absence of the order is itself the evidence
        refs = [ev["evidence_ref"] for ev in ctx.evidence.values()]
        decision = Decision("insufficient_evidence", "needs_investigation", 0.4,
                            "ORDER_NOT_FOUND", [{"party_type": "unknown", "party_id": None}],
                            actions=["ESCALATE_TO_MANUAL_REVIEW"])
        entities = {"order_ids": [order_id], "item_ids": [], "seller_ids": [],
                    "payment_references": [], "shipment_ids": []}
    else:
        facts = {"order": o["order"], "items": o["items"], "payments": p["payments"],
                 "shipment": s["shipment"], "shipment_queried": s["queried"],
                 "refunds": r["refunds"]}
        decision = decide(facts, hint, case["received_at"])
        topics = _policy_topics(decision.issue, decision.conflicts, hint)
        if topics:
            ctx.assign(POLICY, "READ_POLICY")
            for topic in topics:
                ev = await ctx.fetch(POLICY, "get_policy", key=f"policy:{topic}", topic=topic)
                if ev is None:
                    return degrade("POLICY_UNREACHABLE")
                ctx.emit("policy_decided", POLICY, decision_code=f"APPLY_{topic.upper()}",
                         evidence_refs=[ev["evidence_ref"]])
            ctx.handoff(POLICY, "POLICY_READ")
        used = [k for k in decision.ref_keys if k != "policy"]
        used += [k for k in ctx.evidence if k.startswith("policy:")]
        refs = [ctx.ref(k) for k in used if ctx.ref(k)]
        entities = {
            "order_ids": [order_id],
            "item_ids": [i["item_id"] for i in facts["items"]],
            "seller_ids": sorted({i["seller_id"] for i in facts["items"]}),
            "payment_references": [x["payment_reference"] for x in facts["payments"]],
            "shipment_ids": [s["shipment"]["shipment_id"]] if s["shipment"] else [],
        }

    out = {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {"primary_issue": decision.issue, "case_status": decision.status,
                       "confidence": decision.confidence},
        "affected_entities": entities,
        "root_cause_analysis": {"ranked_causes": [{"cause_code": decision.cause, "rank": 1}],
                                "responsible_parties": decision.parties},
        "evidence_refs": list(dict.fromkeys(refs))[:30],
        "data_conflicts": decision.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(sum(ln["amount_brl"] for ln in decision.lines)),
            "refund_lines": decision.lines,
        },
        "resolution_actions": decision.actions,
    }
    out, verdict = verify(out, ctx)
    ctx.emit("verification_completed", VERIFIER, decision_code=verdict,
             evidence_refs=out["evidence_refs"] or None)
    return out
