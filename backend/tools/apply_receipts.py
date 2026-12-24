"""Load explicit external events into a new, isolated development database."""

import argparse
import hashlib
import json
import sys
from contextlib import closing
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.platform import receipts_v8, store  # noqa: E402
from app.platform.sales_clock_v8 import sample_time  # noqa: E402

# Independent channel data for the 2250 / 50 t contract, not derived from a
# platform payout. Separate decisions, transfers and sampling can arrive later.
FIXINGS = [
    {"date": f"2026-10-{day}", "price": price}
    for day, price in enumerate((2189, 2189, 2190, 2203, 2212), 19)
]
STAGES = (
    "late",
    "supplement1",
    "supplement2",
    "accepted",
    "issued",
    "progress",
    "four",
    "five",
    "assessment",
    "approval",
    "partial",
    "paid",
    "repeat",
    "wrong",
    "changed",
)


def sample_event(row, stage):
    if stage == "settled":
        stage = "progress"
    index = STAGES.index("supplement1" if stage == "conflict" else stage) + 1
    token = hashlib.sha256(row["handoff_id"].encode()).hexdigest()[:20]
    event = {
        key: row[key]
        for key in (
            "project_id",
            "handoff_id",
            "proposal_id",
            "version",
            "quote_id",
            "customer_ref",
        )
    }
    snapshot = json.loads(row["payload"])
    settled = stage in (
        "progress",
        "four",
        "five",
        "assessment",
        "approval",
        "partial",
        "paid",
        "repeat",
    )
    at = sample_time(row["dispatched_at"], snapshot["product"], index, settled)
    event.update(event_id=f"EV-{token}-{index}", step_no=index, occurred_at=at)
    reasons = {
        "late": "请核对原申请中的采价日期",
        "supplement1": "请补充种植面积证明",
        "supplement2": "请补充预计售粮数量依据",
        "conflict": "请补充新的申请材料",
        "wrong": "请核实投保材料",
    }
    if stage in reasons:
        if stage == "wrong":
            event["quote_id"] = f"Q-{token}-other"
        return dict(event, status="supplement", reason=reasons[stage])
    if stage == "accepted":
        return dict(event, status="accepted", acceptance_no=f"AC-{token}")
    if stage == "issued":
        return dict(event, status="issued", policy_no=f"PL-{token}")
    if stage == "progress":
        return dict(event, status="settled")

    quote = snapshot["quote"]
    if stage == "changed":
        return dict(event, status="quote_changed", external_premium=quote["premium"] + 50)
    product = snapshot["product"]
    if (
        product["ticker"] != "C2701"
        or product["fixing_dates"] != [x["date"] for x in FIXINGS]
        or product["price_field"] != "settlePrice"
        or product["guarantee_price"] != 2250
        or product["deductible_per_ton"] != 0
        or product["payout_cap_per_ton"] != 600
        or quote["insured_tons"] != 50
    ):
        raise ValueError("预置核验明细仅适用于 C2701 指定五日、2250 档、50 吨")
    if stage in ("four", "five"):
        detail = {
            "ticker": "C2701",
            "price_field": "settlePrice",
            "fixings": FIXINGS[:4] if stage == "four" else FIXINGS[4:],
        }
    elif stage == "assessment":
        detail = {
            "assessment": {
                "decision": "confirm_rule",
                "amount": 2670,
                "reason": "按五日结算均价核对承保数量及赔付上限",
            }
        }
    elif stage == "approval":
        detail = {"approval": {"amount": 2670}}
    else:
        first = stage == "partial"
        detail = {
            "funds": [
                {"fund_no": f"FD-{token}-{1 if first else 2}", "amount": 1000 if first else 1670}
            ]
        }
    return dict(event, status="settled", settlement=detail)


def apply_stages(handoff_id, stages, *, proposal_id=None):
    seed = proposal_id is not None
    receipts_v8.require_isolation(seed=seed)
    with closing(store.connect()) as conn:
        row = receipts_v8.original(conn, handoff_id)
    if seed and (row["proposal_id"] != proposal_id or row["project_id"] != "PRJ-001"):
        raise ValueError("样本流水与刚创建的建议书不符")
    events = [sample_event(row, stage) for stage in stages]
    return receipts_v8.deliver(row["channel_id"], events, seed=seed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handoff_id", nargs="?")
    parser.add_argument("events", nargs="*")
    parser.add_argument("--channel")
    parser.add_argument("--file", type=Path)
    args = parser.parse_args()
    receipts_v8.require_isolation()
    if args.file or args.channel:
        if args.handoff_id or not (args.file and args.channel):
            parser.error("--channel 与 --file 需成对提供，不能与样本参数混用")
        with args.file.open("rb") as stream:
            events = receipts_v8.parse_events(stream.read(1_048_577))
        results = receipts_v8.deliver(args.channel, events)
    else:
        if not args.events or any(x not in (*STAGES, "conflict", "settled") for x in args.events):
            parser.error("请指定交接号和事件名：" + " ".join((*STAGES, "conflict", "settled")))
        results = apply_stages(args.handoff_id, args.events)
    print(json.dumps(results[0] if len(results) == 1 else results, ensure_ascii=False))


if __name__ == "__main__":
    main()
