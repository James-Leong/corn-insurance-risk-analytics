"""Channel event intake and read-only reconciliation against the handoff snapshot."""

import json
import os
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.platform import core_v3, store
from app.platform.portal_v3 import reject
from app.platform.sales_clock_v8 import sample_time


def require_isolation(*, seed=False):
    """The launcher also checks the identity of the newly created container."""
    url = urlsplit(os.environ.get("PLATFORM_DATABASE_URL", ""))
    purposes = {"qa", "dev", "user"} if seed else {"qa", "dev"}
    if not (
        os.environ.get("V8_ISOLATED") == "1"
        and os.environ.get("V8_PURPOSE") in purposes
        and os.environ.get("APP_ENV") == "demo"
        and url.scheme == "mysql"
        and url.hostname == "127.0.0.1"
        and url.port
        and url.port not in (3306, 3313)
        and url.path == "/grain_guard"
        and not url.query
        and not url.fragment
    ):
        raise ValueError("仅允许由隔离实例启动器指定本次新建的本地开发库")


def original(conn, handoff_id):
    """Read immutable identifiers, never infer a target from the latest case."""
    row = conn.execute(
        """SELECT h.handoff_id,h.project_id,h.channel_id,h.created_at,h.proposal_id,h.version,
                  d.created_at AS dispatched_at,
                  p.quote_id,p.payload,i.customer_ref,d.payload AS outbound
           FROM v3_handoffs h
           JOIN v3_proposals p ON p.proposal_id=h.proposal_id AND p.version=h.version
                AND p.project_id=h.project_id AND p.actor_id=h.actor_id
           JOIN v3_intents i ON i.proposal_id=p.proposal_id AND i.version=p.version
                AND i.actor_id=h.actor_id
           JOIN v8_channel_dispatch d ON d.handoff_id=h.handoff_id
                AND d.project_id=h.project_id AND d.channel_id=h.channel_id
           WHERE h.handoff_id=?""",
        (handoff_id,),
    ).fetchone()
    if not row or row["handoff_id"] != handoff_id:
        raise ValueError("找不到指定交接流水及其原始渠道记录")
    outbound = json.loads(row["outbound"])
    if not isinstance(outbound, dict) or any(
        outbound.get(k) != row[k]
        for k in ("project_id", "proposal_id", "version", "handoff_id", "customer_ref", "quote_id")
    ):
        raise ValueError("渠道交接记录与原建议书不一致")
    return dict(row)


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("事件包含重复字段")
        data[key] = value
    return data


def _invalid_number(_value):
    raise ValueError("事件数值必须有限")


def parse_events(raw):
    """Parse a bounded JSON batch without silently replacing ambiguous fields."""
    if len(raw) > 1_048_576:
        raise ValueError("单批回执不能超过 1 MiB")
    events = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_number)
    if isinstance(events, dict):
        events = [events]
    if not isinstance(events, list) or not 1 <= len(events) <= 100:
        raise ValueError("每批应提供 1 至 100 条回执")
    for event in events:
        if not isinstance(event, dict) or not all(
            isinstance(event.get(k), str) and event[k].strip()
            for k in ("handoff_id", "event_id", "project_id")
        ):
            raise ValueError("回执缺少流水、事件编号或项目")
    json.dumps(events, allow_nan=False)
    return events


def deliver(channel_id, events, *, seed=False):
    """Each event has its own transaction, including rejected-event audit records."""
    require_isolation(seed=seed)
    if not isinstance(channel_id, str) or not channel_id.strip():
        raise ValueError("须独立指定回执来源渠道")
    results = []
    for event in events:
        with store.transaction() as conn:
            result = ingest(conn, channel_id, event)
        results.append(
            {
                "event_id": event["event_id"],
                "accepted": result["accepted"],
                "duplicate": result["duplicate"],
                "reason": result.get("reason"),
            }
        )
    return results


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,80}$")]
Reason = Annotated[str, Field(pattern=r"\S", max_length=200)]
Money = Annotated[float, Field(ge=0, lt=1e13, multiple_of=0.01)]


class Fixing(Wire):
    date: str
    price: float = Field(gt=0, lt=1e10, multiple_of=0.01)


class Amount(Wire):
    amount: Money


class Assessment(Amount):
    decision: Literal["confirm_rule", "adjust"]
    reason: Reason


class Fund(Amount):
    fund_no: Identifier = Field(max_length=48)


class Settlement(Wire):
    ticker: str | None = None
    price_field: str | None = None
    fixings: list[Fixing] | None = Field(default=None, min_length=1, max_length=5)
    assessment: Assessment | None = None
    approval: Amount | None = None
    funds: list[Fund] | None = Field(default=None, min_length=1, max_length=500)


class Event(Wire):
    project_id: Identifier
    handoff_id: Identifier
    proposal_id: Identifier
    version: int = Field(ge=1)
    quote_id: Identifier
    customer_ref: Identifier
    event_id: Identifier
    step_no: int = Field(ge=1, le=2147483647)
    status: Literal["draft", "supplement", "accepted", "quote_changed", "issued", "settled"]
    occurred_at: str = Field(max_length=40)
    acceptance_no: Identifier | None = None
    draft_no: Identifier | None = None
    policy_no: Identifier | None = None
    reason: Reason | None = None
    external_premium: Money | None = None
    settlement: Settlement | None = None


def _key(*parts):
    return sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _history(conn, handoff_id):
    rows = conn.execute(
        "SELECT receipt_id,payload,step_no,status FROM v3_core_receipts WHERE handoff_id=? ORDER BY step_no",
        (handoff_id,),
    ).fetchall()
    history = []
    for row in rows:
        event = json.loads(row["payload"])
        if (
            event.get("status") != row["status"]
            or event.get("step_no") != row["step_no"]
            or event.get("handoff_id") != handoff_id
        ):
            reject(409, "进度与原回执不符，请核查交接流水")
        history.append((row["receipt_id"], event))
    return history


def _record_conflict(conn, channel, event, message):
    def field(value, length):
        return value[:length] if isinstance(value, str) else ""

    body = event if isinstance(event, dict) else {}
    conn.execute(
        "INSERT IGNORE INTO v8_channel_conflicts "
        "(conflict_id,channel_id,event_id,handoff_id,reason,received_at) VALUES (?,?,?,?,?,?)",
        (
            _key(channel, event, message),
            field(channel, 80),
            field(body.get("event_id"), 80),
            field(body.get("handoff_id"), 48),
            message,
            core_v3.now(),
        ),
    )
    return {"accepted": False, "duplicate": False, "reason": message}


def _validate_progress(event, previous):
    try:
        at = datetime.fromisoformat(event["occurred_at"])
    except ValueError as exc:
        raise ValueError("回执时间无效") from exc
    if at.tzinfo is None:
        raise ValueError("外部发生时间缺少时区")
    status = event["status"]
    required = {
        "draft": "draft_no",
        "accepted": "acceptance_no",
        "issued": "policy_no",
        "supplement": "reason",
        "quote_changed": "external_premium",
    }
    if status in required and event.get(required[status]) is None:
        raise ValueError("进度回执缺少必要字段")
    if (
        ("settlement" in event and status != "settled")
        or ("external_premium" in event and status != "quote_changed")
        or ("policy_no" in event and status not in ("issued", "settled"))
        or ("acceptance_no" in event and status in ("draft", "quote_changed"))
    ):
        raise ValueError("进度与回执内容不符")
    if not previous:
        return
    last = previous[-1][1]
    if event["step_no"] <= last["step_no"] or at < datetime.fromisoformat(last["occurred_at"]):
        raise ValueError("迟到或同序回执，保留已确认进度")
    if (
        last["status"] == "settled"
        and status != "settled"
        or last["status"] == "issued"
        and status not in ("issued", "settled")
        or last["status"] != "draft"
        and status == "draft"
    ):
        raise ValueError("进度回退，保留已确认进度")
    for key in ("draft_no", "acceptance_no", "policy_no"):
        if key in event and any(key in old and old[key] != event[key] for _, old in previous):
            raise ValueError("外部业务编号与原回执不符")


def _combine(history, product):
    """Reject revisions of a received fact. Permit identical partial retransmission."""
    dates, funds, decisions = {}, {}, {}
    fund_keys = set()
    for receipt_id, event in history:
        if (detail := event.get("settlement")) is None:
            continue
        if not any(k in detail for k in ("fixings", "assessment", "approval", "funds")):
            raise ValueError("空明细应仅回传进度")
        if any(detail.get(k, product[k]) != product[k] for k in ("ticker", "price_field")):
            raise ValueError("采价合约或字段不符")
        if "fixings" in detail and not ("ticker" in detail and "price_field" in detail):
            raise ValueError("采价来源缺失")
        for point in detail.get("fixings", []):
            day, price = point["date"], point["price"]
            if (
                day not in product["fixing_dates"]
                or dates.setdefault(day, (price, receipt_id))[0] != price
            ):
                raise ValueError("合同采价日错误或同日价格冲突")
        for key in ("assessment", "approval"):
            if (
                key in detail
                and decisions.setdefault(key, (detail[key], receipt_id))[0] != detail[key]
            ):
                raise ValueError("核定或批准回执冲突")
        for fund in detail.get("funds", []):
            no, amount = fund["fund_no"], fund["amount"]
            # MySQL's default collation treats case variants as the same primary key.
            if no not in funds and no.casefold() in fund_keys:
                raise ValueError("资金流水编号大小写冲突")
            fund_keys.add(no.casefold())
            if amount <= 0 or funds.setdefault(no, (amount, receipt_id))[0] != amount:
                raise ValueError("资金流水无效或同号金额冲突")
    return dates, funds, decisions


def _rule(product, tons, dates):
    fixings = [
        {"date": day, "price": dates[day][0]} for day in product["fixing_dates"] if day in dates
    ]
    if len(fixings) != 5 or len(dates) != 5:
        return fixings, None, None
    mean = core_v3.mean_price(fixings)
    return fixings, mean, core_v3.calculate(product, tons, mean)


def _project(conn, receipt, product, tons, combined):
    dates, funds, decisions = combined
    for date, (price, source) in dates.items():
        if source == receipt:
            conn.execute(
                "INSERT INTO v3_core_fixings (receipt_id,ticker,price_field,fixing_date,price) VALUES (?,?,?,?,?)",
                (source, product["ticker"], product["price_field"], date, price),
            )
    for no, (amount, source) in funds.items():
        if source == receipt:
            conn.execute(
                "INSERT INTO v3_core_funds (fund_no,receipt_id,amount) VALUES (?,?,?)",
                (no, source, amount),
            )
    if "approval" in decisions:
        decision, source = decisions["approval"]
        if source == receipt:
            conn.execute(
                "INSERT INTO v3_core_approvals (receipt_id,approved_amount) VALUES (?,?)",
                (source, decision["amount"]),
            )
    if "assessment" in decisions:
        decision, source = decisions["assessment"]
        _, mean, rule = _rule(product, tons, dates)
        # A decision may arrive before the final fixing. Keep its original receipt
        # and defer the derived columns until all five prices are available.
        if (
            mean is not None
            and not conn.execute(
                "SELECT receipt_id FROM v3_core_assessments WHERE receipt_id=?", (source,)
            ).fetchone()
        ):
            conn.execute(
                "INSERT INTO v3_core_assessments (receipt_id,mean_price,rule_amount,assessed_amount,assessment_reason) VALUES (?,?,?,?,?)",
                (source, mean, rule, decision["amount"], decision["reason"]),
            )


def ingest(conn, channel_id, event):
    """Receive one event under the caller's business transaction and write lock."""
    try:
        parsed = Event.model_validate(event)
    except ValidationError:
        return _record_conflict(conn, channel_id, event, "回执格式不符")
    body = parsed.model_dump(exclude_none=True)
    try:
        row = original(conn, parsed.handoff_id)
    except ValueError:
        return _record_conflict(conn, channel_id, body, "交接流水不存在或归属不符")
    if row["channel_id"] != channel_id or any(
        row[k] != body[k]
        for k in ("project_id", "proposal_id", "version", "quote_id", "customer_ref")
    ):
        return _record_conflict(conn, channel_id, body, "渠道或原流水归属不符")
    receipt = "RC-" + _key(channel_id, parsed.event_id)[:40]
    existing = conn.execute(
        "SELECT payload FROM v3_core_receipts WHERE receipt_id=?", (receipt,)
    ).fetchone()
    if existing:
        if json.loads(existing["payload"]) == body:
            return {"accepted": True, "duplicate": True}
        return _record_conflict(conn, channel_id, body, "同号事件内容冲突")
    previous = _history(conn, parsed.handoff_id)
    snapshot = json.loads(row["payload"])
    product = snapshot["product"]
    try:
        _validate_progress(body, previous)
        combined = _combine([*previous, (receipt, body)], product)
        for no, (_, source) in combined[1].items():
            if (
                source == receipt
                and conn.execute(
                    "SELECT fund_no FROM v3_core_funds WHERE fund_no=?", (no,)
                ).fetchone()
            ):
                raise ValueError("资金流水已归属其他回执")
    except ValueError as exc:
        return _record_conflict(conn, channel_id, body, str(exc))
    conn.execute(
        "INSERT INTO v3_core_receipts (receipt_id,handoff_id,step_no,status,created_at,payload) VALUES (?,?,?,?,?,?)",
        (
            receipt,
            parsed.handoff_id,
            parsed.step_no,
            parsed.status,
            core_v3.now(),
            json.dumps(body, ensure_ascii=False, allow_nan=False),
        ),
    )
    if parsed.settlement is not None:
        _project(conn, receipt, product, snapshot["quote"]["insured_tons"], combined)
    return {"accepted": True, "duplicate": False}


def _evidence(conn, handoff_id, proposal, history):
    """Compare projections with their original messages, including late detail batches."""
    product = proposal["product"]
    tons = proposal["quote"]["insured_tons"]
    dates, transfers, decisions = _combine(history, product)
    if not (dates or transfers or decisions):
        return None

    def rows(table):
        return conn.execute(
            f"SELECT d.* FROM v3_core_{table} d JOIN v3_core_receipts r "
            "ON d.receipt_id=r.receipt_id WHERE r.handoff_id=?",
            (handoff_id,),
        ).fetchall()

    checks = {}
    messages = []

    def check(key, ok, message):
        checks[key] = bool(ok)
        if not ok:
            messages.append(message)

    samples = rows("fixings")
    matches = len(samples) == len(dates) and all(
        dates.get(x["fixing_date"]) == (float(x["price"]), x["receipt_id"])
        and x["ticker"] == product["ticker"]
        and x["price_field"] == product["price_field"]
        for x in samples
    )
    fixings, mean, rule = _rule(product, tons, dates if matches else {})
    check("fixings", mean is not None, "采价未齐或明细与原回执不符，请按原流水补查")
    check("rule", rule is not None, "五日采价未核实，暂不能复算规则额")

    assessment, assessment_id = decisions.get("assessment", ({}, None))
    decision = assessment.get("decision")
    assessed = assessment.get("amount")
    adjustment = (
        core_v3.rounded_price(assessed - rule)
        if assessed is not None and rule is not None
        else None
    )
    recorded = rows("assessments")
    check(
        "assessment",
        adjustment is not None
        and len(recorded) == 1
        and recorded[0]["receipt_id"] == assessment_id
        and float(recorded[0]["mean_price"]) == mean
        and float(recorded[0]["rule_amount"]) == rule
        and float(recorded[0]["assessed_amount"]) == assessed
        and recorded[0]["assessment_reason"] == assessment["reason"]
        and assessed <= tons * product["payout_cap_per_ton"]
        and (
            (decision == "confirm_rule" and adjustment == 0)
            or (decision == "adjust" and adjustment != 0)
        ),
        "尚未收到核定明细" if assessed is None else "核定依据或金额与采价、规则及原回执待核对",
    )
    approval, approval_id = decisions.get("approval", ({}, None))
    approved = approval.get("amount")
    approvals = rows("approvals")
    check(
        "approval",
        approved is not None
        and approved == assessed
        and len(approvals) == 1
        and approvals[0]["receipt_id"] == approval_id
        and float(approvals[0]["approved_amount"]) == approved,
        "尚未收到批准明细" if approved is None else "批准金额与核定或原回执不符",
    )
    payments = rows("funds")
    same = len(payments) == len(transfers) and all(
        transfers.get(p["fund_no"]) == (float(p["amount"]), p["receipt_id"]) for p in payments
    )
    funds = [{"fund_no": no, "amount": value[0]} for no, value in transfers.items()] if same else []
    paid = float(sum(Decimal(str(p["amount"])) for p in funds)) if funds else None
    check(
        "funds",
        paid is not None and paid == approved,
        "尚未收到资金流水" if not transfers else "资金明细与批准金额或原回执不符，请按原流水补查",
    )
    verified = all(checks.values())
    return {
        "receipt_id": next(e["event_id"] for _, e in reversed(history) if "settlement" in e),
        "ticker": product["ticker"],
        "price_field": product["price_field"],
        "fixings": fixings,
        "mean_price": mean,
        "settlement_price": core_v3.rounded_price(mean) if mean is not None else None,
        "insured_tons": tons,
        "rule_amount": rule,
        "assessed_amount": assessed,
        "assessment_reason": assessment.get("reason"),
        "assessment_decision": decision,
        "adjustment_amount": adjustment,
        "approved_amount": approved,
        "paid_amount": paid,
        "fund_no": funds[0]["fund_no"] if funds else None,
        "funds": funds,
        "verified": verified,
        "checks": checks,
        "verification_messages": messages,
        "verification_summary": "核验一致" if verified else "待核实",
        "verification_scope": "按同一交接流水的已收明细与本版条款核对，资金按流水号去重。",
    }


def read_receipts(conn, handoff, proposal, user):
    """Read only. Missing receipts never cause an outbound dispatch or a synthetic state."""
    if (
        "sales" not in user["actions"]
        or handoff["project_id"] != user["project_id"]
        or ("team" not in user["actions"] and handoff["actor_id"] != user["id"])
        or proposal["proposal_id"] != handoff["proposal_id"]
        or proposal["version"] != handoff["version"]
    ):
        reject(404, "交接流水不存在或无权查看")
    key = handoff["handoff_id"]
    history = _history(conn, key)
    # Only legacy local samples are projected. Imported channel times remain authoritative.
    projected = proposal.get("archived") and "recorded_at" in proposal
    result = {
        k: handoff[k]
        for k in ("handoff_id", "proposal_id", "version", "actor_id", "channel_id", "status")
    }
    result.update(
        customer_ref=proposal["customer_ref"],
        quote_id=proposal["quote"]["quote_id"],
        original_premium=proposal["quote"]["premium"],
        basis_id=proposal["basis_id"],
        draft_no=None,
        acceptance_no=None,
        policy_no=None,
        reason=None,
        updated_at=proposal["created_at"] if projected else handoff["created_at"],
        receipts=[],
        evidence=None,
    )
    for receipt_id, event in history:
        if (
            receipt_id != "RC-" + _key(handoff["channel_id"], event["event_id"])[:40]
            or event["project_id"] != user["project_id"]
            or any(
                event[k] != result[k]
                for k in ("handoff_id", "proposal_id", "version", "customer_ref", "quote_id")
            )
        ):
            reject(409, "回执来源或业务归属不符，请核实原流水")
        for field in ("draft_no", "acceptance_no", "policy_no", "external_premium"):
            if field in event:
                result[field] = event[field]
        at = event["occurred_at"]
        if (
            projected
            and event["event_id"]
            == f"EV-{sha256(key.encode()).hexdigest()[:20]}-{event['step_no']}"
        ):
            at = sample_time(
                proposal["created_at"],
                proposal["product"],
                event["step_no"],
                event["status"] == "settled",
            )
        result.update(status=event["status"], reason=event.get("reason"), updated_at=at)
        result["receipts"].append(
            {
                "receipt_id": receipt_id,
                "event_id": event["event_id"],
                "status": event["status"],
                "reason": event.get("reason"),
                "created_at": at,
            }
        )
    if "details" in user["actions"] and history:
        result["evidence"] = _evidence(conn, key, proposal, history)
    return result
