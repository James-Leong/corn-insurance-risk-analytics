"""Database-backed insurer channel adapter. Reads never generate new events."""

import json

from app.platform import core_v3, receipts_v8, store


def dispatch(channel, envelope):
    """The caller must commit the unique handoff before contacting this adapter."""
    key = envelope["handoff_id"]
    with store.transaction() as conn:
        if conn.execute(
            "SELECT handoff_id FROM v8_channel_dispatch WHERE handoff_id=?", (key,)
        ).fetchone():
            return
        status = "transferred" if channel["delivery"] == "redirect" else "pending"
        conn.execute(
            "INSERT INTO v8_channel_dispatch(handoff_id,project_id,channel_id,status,payload,created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                key,
                envelope["project_id"],
                channel["channel_id"],
                status,
                json.dumps(envelope, allow_nan=False),
                channel.get("business_at") or core_v3.now(),
            ),
        )
        if channel["delivery"] == "accepted":
            event = {
                k: envelope[k]
                for k in (
                    "project_id",
                    "handoff_id",
                    "proposal_id",
                    "version",
                    "quote_id",
                    "customer_ref",
                )
            }
            receipts_v8.ingest(
                conn,
                channel["channel_id"],
                {
                    **event,
                    "event_id": core_v3.identifier("EV"),
                    "status": "accepted",
                    "step_no": 1,
                    "acceptance_no": core_v3.identifier("AC"),
                    "occurred_at": channel.get("business_at") or core_v3.now(),
                },
            )
