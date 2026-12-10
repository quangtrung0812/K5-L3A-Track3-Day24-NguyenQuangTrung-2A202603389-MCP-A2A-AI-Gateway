from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

MONEY_TOLERANCE = 0.02
MAX_TRACE_REFS = 20
MAX_OUTPUT_REFS = 30

_PAYMENT_HINT_RE = re.compile(
    r"\b(charged twice|double charge|more than one charge|same charge twice|"
    r"charged more|does not match|wrong with the payment|several payments)\b",
    re.IGNORECASE,
)
_CANCELED_HINT_RE = re.compile(r"\b(canceled|cancelled|refund)\b", re.IGNORECASE)
_UNAVAILABLE_HINT_RE = re.compile(r"\b(out of stock|unavailable)\b", re.IGNORECASE)
_DELIVERY_HINT_RE = re.compile(
    r"\b(late|promised date|never received|shipping|arrived)\b",
    re.IGNORECASE,
)


def _round_brl(value: float) -> float:
    rounded = round(float(value), 2)
    return 0.0 if abs(rounded) < 1e-9 else rounded


def _unique(items: list[str], limit: int = 20) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))[:limit]


def _parse_dt(value: Any) -> datetime | None:
    """Parse timestamps formatted as 'YYYY-MM-DD HH:MM:SS' or ISO-8601 into naive UTC."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def classify_complaint(message: str) -> str:
    """Rule-based initial routing hint from customer complaint text (never ground truth)."""
    if _UNAVAILABLE_HINT_RE.search(message):
        return "unavailable"
    if _PAYMENT_HINT_RE.search(message):
        return "payment"
    if _DELIVERY_HINT_RE.search(message):
        return "delivery"
    if _CANCELED_HINT_RE.search(message):
        return "canceled_or_refund"
    return "unknown"


class CaseTracer:
    """Emit observable trace events and track received/consumed evidence refs per case."""

    def __init__(self, trace: TraceWriter, case_id: str) -> None:
        self._trace = trace
        self.case_id = case_id
        self.consumed_refs: set[str] = set()
        self.received_refs: set[str] = set()

    def assign(self, target: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consumed(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> str:
        ref = str(evidence["evidence_ref"])
        self.received_refs.add(ref)
        self.consumed_refs.add(ref)
        self._trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return ref

    def handoff(self, actor: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, evidence_refs: list[str]) -> None:
        self._trace.emit(
            case_id=self.case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=_unique(evidence_refs, MAX_TRACE_REFS),
        )

    def verified(self, decision_code: str, evidence_refs: list[str]) -> None:
        self._trace.emit(
            case_id=self.case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=decision_code,
            evidence_refs=_unique(evidence_refs, MAX_TRACE_REFS),
        )


@dataclass
class OrderReport:
    order_id: str
    found: bool
    order_status: str | None = None
    order_data: dict[str, Any] = field(default_factory=dict)
    order_ref: str | None = None
    items_loaded: bool = False
    items: list[dict[str, Any]] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    items_total_brl: float = 0.0
    freight_total_brl: float = 0.0
    latest_shipping_limit: datetime | None = None
    items_ref: str | None = None
    seller_refs: list[str] = field(default_factory=list)


@dataclass
class PaymentReport:
    found: bool
    payments: list[dict[str, Any]] = field(default_factory=list)
    captured: list[dict[str, Any]] = field(default_factory=list)
    captured_total_brl: float = 0.0
    payment_references: list[str] = field(default_factory=list)
    duplicate_captures: list[dict[str, Any]] = field(default_factory=list)
    payment_ref: str | None = None


@dataclass
class RefundReport:
    found: bool
    refunds: list[dict[str, Any]] = field(default_factory=list)
    refund_ref: str | None = None


@dataclass
class ShipmentReport:
    found: bool
    shipment_id: str | None = None
    carrier_id: str | None = None
    status: str | None = None
    delivered_at: datetime | None = None
    handed_to_carrier_at: datetime | None = None
    estimated_delivery_date: datetime | None = None
    shipping_limit_date: datetime | None = None
    raw_delivered_at: str | None = None
    raw_handed_at: str | None = None
    shipment_ref: str | None = None


async def run_order_lookup(
    case_id: str,
    order_id: str,
    gateway: ResilientGateway,
    tracer: CaseTracer,
) -> OrderReport:
    """Order/Item specialist (step 1): calls get_order."""
    tracer.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=case_id, order_id=order_id)
    order_ref = tracer.consumed("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]

    if order_data.get("found") is False:
        tracer.handoff("order-agent", "ORDER_NOT_FOUND")
        return OrderReport(
            order_id=order_id, found=False, order_data=order_data, order_ref=order_ref
        )

    status = str(order_data.get("order_status") or "").lower()
    tracer.handoff("order-agent", f"ORDER_FOUND_{status.upper() or 'UNKNOWN'}")
    return OrderReport(
        order_id=order_id,
        found=True,
        order_status=status,
        order_data=order_data,
        order_ref=order_ref,
    )


async def load_order_items(
    case_id: str,
    order_rep: OrderReport,
    gateway: ResilientGateway,
    tracer: CaseTracer,
    *,
    fetch_sellers: bool = False,
) -> OrderReport:
    """Order/Item specialist (step 2): calls get_order_items (and get_seller if requested)."""
    if not order_rep.items_loaded:
        tracer.assign("order-agent", "LOOKUP_ORDER_ITEMS")
        items_ev = await gateway.call(
            "get_order_items", case_id=case_id, order_id=order_rep.order_id
        )
        order_rep.items_ref = tracer.consumed("order-agent", "get_order_items", items_ev)
        items = list(items_ev["data"].get("items") or [])
        order_rep.items = items
        order_rep.items_loaded = True
        order_rep.item_ids = _unique([str(it["item_id"]) for it in items if it.get("item_id")])
        order_rep.seller_ids = _unique(
            [str(it["seller_id"]) for it in items if it.get("seller_id")]
        )
        items_price = sum(float(it.get("price", 0.0)) for it in items)
        freight_total = sum(float(it.get("freight_value", 0.0)) for it in items)
        order_rep.items_total_brl = _round_brl(items_price + freight_total)
        order_rep.freight_total_brl = _round_brl(freight_total)

        limits = [
            dt
            for it in items
            if (dt := _parse_dt(it.get("shipping_limit_date"))) is not None
        ]
        order_rep.latest_shipping_limit = max(limits) if limits else None

        if fetch_sellers and order_rep.seller_ids:
            for seller_id in order_rep.seller_ids:
                seller_ev = await gateway.call("get_seller", case_id=case_id, seller_id=seller_id)
                order_rep.seller_refs.append(
                    tracer.consumed("order-agent", "get_seller", seller_ev)
                )

        tracer.handoff("order-agent", f"ITEMS_LOADED_{len(items)}")
    return order_rep


async def run_payment_agent(
    case_id: str,
    order_id: str,
    gateway: ResilientGateway,
    tracer: CaseTracer,
) -> PaymentReport:
    """Payment specialist: only calls get_payments."""
    tracer.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=case_id, order_id=order_id)
    pay_ref = tracer.consumed("payment-agent", "get_payments", pay_ev)
    pay_data = pay_ev["data"]

    if pay_data.get("found") is False:
        tracer.handoff("payment-agent", "PAYMENTS_NOT_FOUND")
        return PaymentReport(found=False, payment_ref=pay_ref)

    payments = list(pay_data.get("payments") or [])
    captured = [p for p in payments if str(p.get("status", "captured")).lower() == "captured"]
    captured_total = _round_brl(sum(float(p.get("payment_value", 0.0)) for p in captured))
    pay_refs = _unique(
        [str(p["payment_reference"]) for p in payments if p.get("payment_reference")]
    )

    groups: dict[tuple[str, float], list[dict[str, Any]]] = defaultdict(list)
    for payment in captured:
        auth_id = str(payment.get("authorization_id") or "")
        if auth_id:
            groups[(auth_id, _round_brl(float(payment.get("payment_value", 0.0))))].append(payment)

    duplicates: list[dict[str, Any]] = []
    for group in groups.values():
        if len(group) >= 2:
            ordered = sorted(
                group,
                key=lambda p: (
                    int(p.get("payment_sequential", 0)),
                    str(p.get("captured_at") or ""),
                ),
            )
            duplicates.extend(ordered[1:])

    decision = "DUPLICATE_CAPTURE_FOUND" if duplicates else f"CAPTURED_{len(captured)}"
    tracer.handoff("payment-agent", decision)
    return PaymentReport(
        found=True,
        payments=payments,
        captured=captured,
        captured_total_brl=captured_total,
        payment_references=pay_refs,
        duplicate_captures=duplicates,
        payment_ref=pay_ref,
    )


async def run_refund_agent(
    case_id: str,
    order_id: str,
    gateway: ResilientGateway,
    tracer: CaseTracer,
) -> RefundReport:
    """Refund specialist: only calls get_refunds."""
    tracer.assign("refund-agent", "CHECK_REFUNDS")
    ref_ev = await gateway.call("get_refunds", case_id=case_id, order_id=order_id)
    ref_ref = tracer.consumed("refund-agent", "get_refunds", ref_ev)
    ref_data = ref_ev["data"]

    if ref_data.get("found") is False:
        tracer.handoff("refund-agent", "REFUNDS_NOT_FOUND")
        return RefundReport(found=False, refund_ref=ref_ref)

    refunds = list(ref_data.get("refunds") or [])
    statuses = sorted({str(rf.get("status") or "").upper() for rf in refunds if rf.get("status")})
    decision = f"REFUNDS_{'_'.join(statuses)}" if statuses else "NO_REFUNDS"
    tracer.handoff("refund-agent", decision[:80])
    return RefundReport(found=True, refunds=refunds, refund_ref=ref_ref)


async def run_shipment_agent(
    case_id: str,
    order_id: str,
    gateway: ResilientGateway,
    tracer: CaseTracer,
) -> ShipmentReport:
    """Shipment specialist: only calls get_shipment."""
    tracer.assign("shipment-agent", "CHECK_SHIPMENT")
    shp_ev = await gateway.call("get_shipment", case_id=case_id, order_id=order_id)
    shp_ref = tracer.consumed("shipment-agent", "get_shipment", shp_ev)
    shp_data = shp_ev["data"]

    if shp_data.get("found") is False:
        tracer.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return ShipmentReport(found=False, shipment_ref=shp_ref)

    status = str(shp_data.get("status") or "").lower()
    tracer.handoff("shipment-agent", f"SHIPMENT_{status.upper() or 'FOUND'}")
    return ShipmentReport(
        found=True,
        shipment_id=str(shp_data["shipment_id"]) if shp_data.get("shipment_id") else None,
        carrier_id=str(shp_data["carrier_id"]) if shp_data.get("carrier_id") else None,
        status=status,
        delivered_at=_parse_dt(shp_data.get("delivered_at")),
        handed_to_carrier_at=_parse_dt(shp_data.get("handed_to_carrier_at")),
        estimated_delivery_date=_parse_dt(shp_data.get("estimated_delivery_date")),
        shipping_limit_date=_parse_dt(shp_data.get("shipping_limit_date")),
        raw_delivered_at=shp_data.get("delivered_at"),
        raw_handed_at=shp_data.get("handed_to_carrier_at"),
        shipment_ref=shp_ref,
    )


async def run_policy_agent(
    case_id: str,
    topic: str,
    decision_code: str,
    gateway: ResilientGateway,
    tracer: CaseTracer,
) -> tuple[dict[str, Any], str]:
    """Policy specialist: only calls get_policy for the requested topic."""
    tracer.assign("policy-agent", f"FETCH_POLICY_{topic.upper()}")
    pol_ev = await gateway.call("get_policy", case_id=case_id, topic=topic)
    pol_ref = tracer.consumed("policy-agent", "get_policy", pol_ev)
    tracer.policy_decided(decision_code, [pol_ref])
    tracer.handoff("policy-agent", f"POLICY_{topic.upper()}_APPLIED")
    return pol_ev["data"], pol_ref


def verify_and_finalize(output: dict[str, Any], tracer: CaseTracer) -> dict[str, Any]:
    """Verifier: no MCP calls; enforces cross-field and evidence invariants."""
    issues: list[str] = []

    assessment = output["assessment"]
    fin = output["financial_resolution"]
    actions = output["resolution_actions"]
    refs = output["evidence_refs"]
    entities = output["affected_entities"]
    primary_issue = assessment["primary_issue"]
    case_status = assessment["case_status"]
    confidence = float(assessment["confidence"])

    refund_sum = _round_brl(sum(float(line["amount_brl"]) for line in fin["refund_lines"]))
    rec_refund = _round_brl(float(fin["recommended_refund_brl"]))
    if abs(refund_sum - rec_refund) > 0.005:
        issues.append("REFUND_SUM_MISMATCH")

    if case_status == "no_action" and (rec_refund > 0.0 or fin["refund_lines"]):
        issues.append("NO_ACTION_HAS_REFUND")

    if case_status == "action_required" and not actions:
        issues.append("ACTION_REQUIRED_NO_ACTIONS")

    if len(actions) != len(set(actions)):
        issues.append("DUPLICATE_ACTIONS")

    if len(refs) != len(set(refs)):
        issues.append("DUPLICATE_EVIDENCE_REFS")

    for ref in refs:
        if ref not in tracer.received_refs or ref not in tracer.consumed_refs:
            issues.append("UNLINKED_EVIDENCE_REF")
            break

    # Check seller responsibility linkage when seller party_id is provided
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if (
            party["party_type"] == "seller"
            and party["party_id"]
            and party["party_id"] not in entities["seller_ids"]
        ):
            issues.append("SELLER_PARTY_NOT_IN_ENTITIES")
            break

    if primary_issue == "insufficient_evidence":
        if case_status != "needs_investigation" or rec_refund > 0.0 or fin["refund_lines"]:
            issues.append("INSUFFICIENT_EVIDENCE_INCONSISTENT")
        if confidence > 0.4:
            issues.append("INSUFFICIENT_EVIDENCE_HIGH_CONFIDENCE")

    if not (0.0 <= confidence <= 1.0):
        issues.append("CONFIDENCE_OUT_OF_RANGE")

    if issues:
        valid_refs = _unique([r for r in refs if r in tracer.consumed_refs], MAX_OUTPUT_REFS)
        downgraded = _build_output(
            case_id=output["case_id"],
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            affected_entities=entities,
            cause_code=f"VERIFIER_DOWNGRADE_{issues[0]}"[:80],
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=valid_refs,
            data_conflicts=output["data_conflicts"],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        tracer.verified(f"DOWNGRADED_{issues[0]}"[:80], valid_refs)
        return downgraded

    tracer.verified("PASS", refs)
    return output


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    affected_entities: dict[str, list[str]],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(confidence, 4),
        },
        "affected_entities": {
            "order_ids": _unique(affected_entities.get("order_ids", [])),
            "item_ids": _unique(affected_entities.get("item_ids", [])),
            "seller_ids": _unique(affected_entities.get("seller_ids", [])),
            "payment_references": _unique(affected_entities.get("payment_references", [])),
            "shipment_ids": _unique(affected_entities.get("shipment_ids", [])),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _unique(evidence_refs, MAX_OUTPUT_REFS),
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round_brl(recommended_refund_brl),
            "refund_lines": refund_lines,
        },
        "resolution_actions": _unique(resolution_actions, 8),
    }


def _detect_delivery_conflicts(
    order_rep: OrderReport, shp_rep: ShipmentReport
) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    if not shp_rep.found:
        return conflicts

    ord_del = _parse_dt(order_rep.order_data.get("order_delivered_customer_date"))
    shp_del = shp_rep.delivered_at
    if ord_del is not None and shp_del is not None and ord_del != shp_del:
        conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )

    ord_car = _parse_dt(order_rep.order_data.get("order_delivered_carrier_date"))
    shp_car = shp_rep.handed_to_carrier_at
    if ord_car is not None and shp_car is not None and ord_car != shp_car:
        conflicts.append(
            {
                "field": "handed_to_carrier_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )
    return conflicts


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator orchestrating Order/Item, Payment, Shipment, Refund, Policy, and Verifier."""
    case_id = str(case["case_id"])
    tracer = CaseTracer(trace, case_id)
    hint = classify_complaint(str(case.get("customer_message") or ""))
    received_at = _parse_dt(case.get("received_at"))

    referenced_orders = list(case.get("referenced_order_ids") or [])
    if not referenced_orders:
        draft = _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            affected_entities={},
            cause_code="NO_ORDER_ID_PROVIDED",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return verify_and_finalize(draft, tracer)

    order_id = str(referenced_orders[0])
    order_rep = await run_order_lookup(case_id, order_id, gateway, tracer)

    # 1. Order not found -> evidence of absence -> insufficient_evidence
    if not order_rep.found:
        draft = _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            affected_entities={"order_ids": [order_id]},
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_rep.order_ref] if order_rep.order_ref else [],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["REQUEST_CUSTOMER_ORDER_DETAILS", "ESCALATE_TO_MANUAL_REVIEW"],
        )
        return verify_and_finalize(draft, tracer)

    entities: dict[str, list[str]] = {
        "order_ids": [order_id],
        "item_ids": [],
        "seller_ids": [],
        "payment_references": [],
        "shipment_ids": [],
    }

    # 2. Unavailable order paid
    if order_rep.order_status == "unavailable":
        await load_order_items(case_id, order_rep, gateway, tracer, fetch_sellers=True)
        entities["item_ids"] = order_rep.item_ids
        entities["seller_ids"] = order_rep.seller_ids
        pay_rep = await run_payment_agent(case_id, order_id, gateway, tracer)
        entities["payment_references"] = pay_rep.payment_references

        if pay_rep.found and pay_rep.captured_total_brl > 0:
            _, pol_ref = await run_policy_agent(
                case_id, "refund", "APPLY_UNAVAILABLE_ORDER_REFUND", gateway, tracer
            )
            refs = [
                r
                for r in [
                    order_rep.order_ref,
                    order_rep.items_ref,
                    *order_rep.seller_refs,
                    pay_rep.payment_ref,
                    pol_ref,
                ]
                if r
            ]
            parties = (
                [{"party_type": "seller", "party_id": sid} for sid in order_rep.seller_ids]
                if order_rep.seller_ids
                else [{"party_type": "platform", "party_id": None}]
            )
            draft = _build_output(
                case_id=case_id,
                primary_issue="unavailable_order_paid",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                cause_code="UNAVAILABLE_ORDER_CAPTURED_PAYMENT",
                responsible_parties=parties,
                evidence_refs=refs,
                data_conflicts=[],
                recommended_refund_brl=pay_rep.captured_total_brl,
                refund_lines=[
                    {
                        "reason_code": "UNAVAILABLE_ORDER_FULL_REFUND",
                        "amount_brl": pay_rep.captured_total_brl,
                        "entity_id": order_id,
                    }
                ],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            return verify_and_finalize(draft, tracer)

    # 3. Canceled order -> check refunds first (refund_failed/pending vs canceled_order_paid)
    if order_rep.order_status == "canceled":
        ref_rep = await run_refund_agent(case_id, order_id, gateway, tracer)
        if ref_rep.found and ref_rep.refunds:
            pay_ids = _unique(
                [
                    str(rf["payment_reference"])
                    for rf in ref_rep.refunds
                    if rf.get("payment_reference")
                ]
            )
            entities["payment_references"] = pay_ids
            failed_refunds = [
                rf for rf in ref_rep.refunds if str(rf.get("status") or "").lower() == "failed"
            ]
            pending_refunds = [
                rf for rf in ref_rep.refunds if str(rf.get("status") or "").lower() == "pending"
            ]

            if failed_refunds:
                _, pol_ref = await run_policy_agent(
                    case_id, "refund_sla", "APPLY_FAILED_REFUND_REISSUE", gateway, tracer
                )
                refund_lines = [
                    {
                        "reason_code": "REISSUE_FAILED_REFUND",
                        "amount_brl": _round_brl(float(rf.get("amount", 0.0))),
                        "entity_id": str(rf.get("refund_id") or order_id),
                    }
                    for rf in failed_refunds
                ]
                refund_total = _round_brl(sum(line["amount_brl"] for line in refund_lines))
                refs = [r for r in [order_rep.order_ref, ref_rep.refund_ref, pol_ref] if r]
                draft = _build_output(
                    case_id=case_id,
                    primary_issue="refund_failed",
                    case_status="action_required",
                    confidence=0.95,
                    affected_entities=entities,
                    cause_code="REFUND_FAILED_AT_PAYMENT_PROVIDER",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=refs,
                    data_conflicts=[],
                    recommended_refund_brl=refund_total,
                    refund_lines=refund_lines,
                    resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                )
                return verify_and_finalize(draft, tracer)

            if pending_refunds:
                _, pol_ref = await run_policy_agent(
                    case_id, "refund_sla", "APPLY_REFUND_PENDING_SLA", gateway, tracer
                )
                expected_dts = [
                    dt
                    for rf in pending_refunds
                    if (dt := _parse_dt(rf.get("expected_by"))) is not None
                ]
                within_sla = (
                    received_at is None
                    or not expected_dts
                    or received_at <= max(expected_dts)
                )
                refs = [r for r in [order_rep.order_ref, ref_rep.refund_ref, pol_ref] if r]
                if within_sla:
                    draft = _build_output(
                        case_id=case_id,
                        primary_issue="refund_pending",
                        case_status="no_action",
                        confidence=0.95,
                        affected_entities=entities,
                        cause_code="REFUND_PENDING_WITHIN_SLA",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=refs,
                        data_conflicts=[],
                        recommended_refund_brl=0.0,
                        refund_lines=[],
                        resolution_actions=["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"],
                    )
                    return verify_and_finalize(draft, tracer)

                # Pending refund exceeded SLA -> escalate without duplicating unapproved refund
                draft = _build_output(
                    case_id=case_id,
                    primary_issue="refund_pending",
                    case_status="action_required",
                    confidence=0.85,
                    affected_entities=entities,
                    cause_code="REFUND_PENDING_SLA_BREACHED",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=refs,
                    data_conflicts=[],
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["ESCALATE_DELAYED_REFUND", "NOTIFY_CUSTOMER"],
                )
                return verify_and_finalize(draft, tracer)

        # No refund record yet -> check payment to confirm canceled_order_paid
        pay_rep = await run_payment_agent(case_id, order_id, gateway, tracer)
        entities["payment_references"] = pay_rep.payment_references
        if pay_rep.found and pay_rep.captured_total_brl > 0:
            _, pol_ref = await run_policy_agent(
                case_id, "refund", "APPLY_CANCELED_ORDER_REFUND", gateway, tracer
            )
            refs = [
                r
                for r in [order_rep.order_ref, pay_rep.payment_ref, ref_rep.refund_ref, pol_ref]
                if r
            ]
            draft = _build_output(
                case_id=case_id,
                primary_issue="canceled_order_paid",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                cause_code="CANCELED_ORDER_CAPTURED_PAYMENT",
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                evidence_refs=refs,
                data_conflicts=[],
                recommended_refund_brl=pay_rep.captured_total_brl,
                refund_lines=[
                    {
                        "reason_code": "CANCELED_ORDER_FULL_REFUND",
                        "amount_brl": pay_rep.captured_total_brl,
                        "entity_id": order_id,
                    }
                ],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            return verify_and_finalize(draft, tracer)

    # 4. Payment complaints (duplicate_charge, payment_mismatch, valid_split_payment)
    if hint in {"payment", "unknown"}:
        await load_order_items(case_id, order_rep, gateway, tracer)
        entities["item_ids"] = order_rep.item_ids
        entities["seller_ids"] = order_rep.seller_ids
        pay_rep = await run_payment_agent(case_id, order_id, gateway, tracer)
        entities["payment_references"] = pay_rep.payment_references

        if pay_rep.found and pay_rep.captured:
            if pay_rep.duplicate_captures:
                _, pol_ref = await run_policy_agent(
                    case_id, "payments", "APPLY_DUPLICATE_CAPTURE_REFUND", gateway, tracer
                )
                refund_lines = [
                    {
                        "reason_code": "DUPLICATE_CAPTURE_REFUND",
                        "amount_brl": _round_brl(float(p["payment_value"])),
                        "entity_id": str(p["payment_reference"]),
                    }
                    for p in pay_rep.duplicate_captures
                ]
                refund_total = _round_brl(sum(line["amount_brl"] for line in refund_lines))
                refs = [
                    r
                    for r in [
                        order_rep.order_ref,
                        order_rep.items_ref,
                        pay_rep.payment_ref,
                        pol_ref,
                    ]
                    if r
                ]
                draft = _build_output(
                    case_id=case_id,
                    primary_issue="duplicate_charge",
                    case_status="action_required",
                    confidence=0.95,
                    affected_entities=entities,
                    cause_code="DUPLICATE_PAYMENT_CAPTURE",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=refs,
                    data_conflicts=[],
                    recommended_refund_brl=refund_total,
                    refund_lines=refund_lines,
                    resolution_actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
                )
                return verify_and_finalize(draft, tracer)

            overcharge = _round_brl(pay_rep.captured_total_brl - order_rep.items_total_brl)
            if order_rep.items and overcharge > MONEY_TOLERANCE:
                _, pol_ref = await run_policy_agent(
                    case_id, "payments", "APPLY_OVERCHARGE_REFUND", gateway, tracer
                )
                entity_id = (
                    str(pay_rep.captured[0]["payment_reference"])
                    if len(pay_rep.captured) == 1 and pay_rep.captured[0].get("payment_reference")
                    else order_id
                )
                refs = [
                    r
                    for r in [
                        order_rep.order_ref,
                        order_rep.items_ref,
                        pay_rep.payment_ref,
                        pol_ref,
                    ]
                    if r
                ]
                draft = _build_output(
                    case_id=case_id,
                    primary_issue="payment_mismatch",
                    case_status="action_required",
                    confidence=0.95,
                    affected_entities=entities,
                    cause_code="PAYMENT_EXCEEDS_ORDER_TOTAL",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=refs,
                    data_conflicts=[],
                    recommended_refund_brl=overcharge,
                    refund_lines=[
                        {
                            "reason_code": "OVERCHARGE_DIFFERENCE_REFUND",
                            "amount_brl": overcharge,
                            "entity_id": entity_id,
                        }
                    ],
                    resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
                )
                return verify_and_finalize(draft, tracer)

            if (
                len(pay_rep.captured) >= 2
                and order_rep.items
                and abs(pay_rep.captured_total_brl - order_rep.items_total_brl) <= MONEY_TOLERANCE
            ):
                _, pol_ref = await run_policy_agent(
                    case_id, "payments", "CONFIRM_VALID_SPLIT_PAYMENT", gateway, tracer
                )
                refs = [
                    r
                    for r in [
                        order_rep.order_ref,
                        order_rep.items_ref,
                        pay_rep.payment_ref,
                        pol_ref,
                    ]
                    if r
                ]
                draft = _build_output(
                    case_id=case_id,
                    primary_issue="valid_split_payment",
                    case_status="no_action",
                    confidence=0.95,
                    affected_entities=entities,
                    cause_code="VALID_SPLIT_PAYMENT_CONFIRMED",
                    responsible_parties=[{"party_type": "customer", "party_id": None}],
                    evidence_refs=refs,
                    data_conflicts=[],
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
                )
                return verify_and_finalize(draft, tracer)

    # 5. Delivery investigation (late_delivery_seller, late_delivery_logistics, unsupported_claim)
    shp_rep = await run_shipment_agent(case_id, order_id, gateway, tracer)
    if shp_rep.shipment_id:
        entities["shipment_ids"] = [shp_rep.shipment_id]

    conflicts = _detect_delivery_conflicts(order_rep, shp_rep)
    data_source_pol_ref: str | None = None
    if conflicts:
        _, data_source_pol_ref = await run_policy_agent(
            case_id, "data_sources", "PREFER_CARRIER_TRACKING_SOURCE", gateway, tracer
        )

    # Authoritative delivery date: shipment (carrier tracking) over order record
    delivered_dt = shp_rep.delivered_at or _parse_dt(
        order_rep.order_data.get("order_delivered_customer_date")
    )
    estimated_dt = (
        _parse_dt(order_rep.order_data.get("order_estimated_delivery_date"))
        or shp_rep.estimated_delivery_date
    )

    if delivered_dt is not None and estimated_dt is not None:
        # Late check strictly compares CALENDAR DAY (not time of day).
        if delivered_dt.date() > estimated_dt.date():
            await load_order_items(case_id, order_rep, gateway, tracer)
            entities["item_ids"] = order_rep.item_ids
            entities["seller_ids"] = order_rep.seller_ids
            _, late_pol_ref = await run_policy_agent(
                case_id, "late_delivery", "APPLY_LATE_DELIVERY_FREIGHT_REFUND", gateway, tracer
            )

            # Seller vs logistics handover check compares FULL DATE AND TIME.
            handed_dt = shp_rep.handed_to_carrier_at or _parse_dt(
                order_rep.order_data.get("order_delivered_carrier_date")
            )
            limit_dt = order_rep.latest_shipping_limit or shp_rep.shipping_limit_date
            is_seller_late = (
                handed_dt is not None and limit_dt is not None and handed_dt > limit_dt
            )

            refs = [
                r
                for r in [
                    order_rep.order_ref,
                    order_rep.items_ref,
                    shp_rep.shipment_ref,
                    late_pol_ref,
                    data_source_pol_ref,
                ]
                if r
            ]

            if is_seller_late:
                parties = (
                    [{"party_type": "seller", "party_id": sid} for sid in order_rep.seller_ids]
                    if order_rep.seller_ids
                    else [{"party_type": "seller", "party_id": None}]
                )
                primary = "late_delivery_seller"
                cause_code = "SELLER_LATE_HANDOVER_TO_CARRIER"
            else:
                parties = [{"party_type": "logistics_provider", "party_id": shp_rep.carrier_id}]
                primary = "late_delivery_logistics"
                cause_code = "CARRIER_TRANSIT_DELAY"

            freight = order_rep.freight_total_brl
            refund_lines = (
                [
                    {
                        "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                        "amount_brl": freight,
                        "entity_id": order_id,
                    }
                ]
                if freight > 0.0
                else []
            )
            draft = _build_output(
                case_id=case_id,
                primary_issue=primary,
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                cause_code=cause_code,
                responsible_parties=parties,
                evidence_refs=refs,
                data_conflicts=conflicts,
                recommended_refund_brl=freight,
                refund_lines=refund_lines,
                resolution_actions=["REFUND_SHIPPING_FEE", "NOTIFY_CUSTOMER"],
            )
            return verify_and_finalize(draft, tracer)

        # Delivered on or before estimated date -> customer claim is contradicted by evidence
        _, late_pol_ref = await run_policy_agent(
            case_id, "late_delivery", "REJECT_UNSUPPORTED_DELIVERY_CLAIM", gateway, tracer
        )
        refs = [
            r
            for r in [
                order_rep.order_ref,
                shp_rep.shipment_ref,
                late_pol_ref,
                data_source_pol_ref,
            ]
            if r
        ]
        draft = _build_output(
            case_id=case_id,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.95,
            affected_entities=entities,
            cause_code="DELIVERED_ON_TIME_CLAIM_UNSUPPORTED",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=refs,
            data_conflicts=conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["SHARE_DELIVERY_PROOF_NO_ACTION"],
        )
        return verify_and_finalize(draft, tracer)

    # 6. Fallback when available evidence cannot resolve the complaint
    refs = [
        r
        for r in [
            order_rep.order_ref,
            order_rep.items_ref,
            shp_rep.shipment_ref,
            data_source_pol_ref,
        ]
        if r
    ]
    draft = _build_output(
        case_id=case_id,
        primary_issue="insufficient_evidence",
        case_status="needs_investigation",
        confidence=0.25,
        affected_entities=entities,
        cause_code="INCOMPLETE_DELIVERY_OR_ORDER_EVIDENCE",
        responsible_parties=[{"party_type": "unknown", "party_id": None}],
        evidence_refs=refs,
        data_conflicts=conflicts,
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
    )
    return verify_and_finalize(draft, tracer)
