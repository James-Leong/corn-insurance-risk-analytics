"""Local insurer simulation uses the frozen catalog clock and a separate real TTL."""

from datetime import UTC, datetime, timedelta

from app.platform import portal_v3
from app.platform.catalog_v8 import BEIJING
from app.platform.portal_v3 import reject

TTL = timedelta(hours=24)


def _parse_time(value):
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is not None:
            return result
    except (TypeError, ValueError):
        pass
    return None


def stamp(value):
    return _parse_time(value) or reject(409, "无法确认计费时间，请重新询价")


def cutoff(basis):
    return min(stamp(basis["expires_at"]), stamp(basis["product"]["sales_cutoff"]))


def issue_times(basis, official):
    now = datetime.now(UTC)
    if not portal_v3.local_demo():
        return {
            "issued_at": now.isoformat(),
            "expires_at": (now + TTL).isoformat() if official else None,
        }
    issued = stamp(basis["business_at"])
    times = {"issued_at": issued.isoformat(), "recorded_at": now.isoformat()}
    if official:
        end = min(issued + TTL, cutoff(basis))
        times.update(expires_at=end.isoformat(), valid_until=(now + (end - issued)).isoformat())
    return times


def project_time(conn, project):
    """Read the project's clock even when the entire catalog has closed."""
    if not portal_v3.local_demo():
        return None
    row = conn.execute("SELECT business_at FROM v8_clock WHERE project_id=?", (project,)).fetchone()
    # Bad project configuration closes sales but cannot erase handoff history.
    if row and _parse_time(row["business_at"]):
        return row["business_at"]
    return None


def expired(q, business_at):
    if q["status"] != "quoted":
        return False
    expires = stamp(q.get("expires_at"))
    now = datetime.now(UTC)
    if "recorded_at" not in q:
        return portal_v3.local_demo() or expires <= now
    recorded = stamp(q["recorded_at"])
    issued = stamp(q["issued_at"])
    duration = expires - issued
    until = stamp(q.get("valid_until"))
    return (
        not timedelta() < duration <= TTL
        or until - recorded != duration
        or not recorded <= now < until
        or not business_at
        or not issued <= stamp(business_at) < expires
    )


def _in_window(row, basis):
    issued = stamp(row["issued_at"])
    end = cutoff(basis)
    return stamp(basis["adopted_at"]) <= issued < end and (
        not row["expires_at"] or issued < stamp(row["expires_at"]) <= end
    )


def project_old_quote(row, basis):
    """Replay the frozen offer, with no new processing lifetime."""
    if row["status"] == "quoted":
        row["expired"] = True
    if _in_window(row, basis):
        return
    origin = stamp(basis["business_at"])
    row["issued_at"] = origin.isoformat()
    if row["status"] == "quoted":
        product = row.get("product", basis["product"])
        row["expires_at"] = min(
            origin + TTL, cutoff(basis), stamp(product["sales_cutoff"])
        ).isoformat()


def project_archive(plan):
    """Read old demo snapshots without rewriting their audit data or reviving a quote."""
    if not portal_v3.local_demo() or "recorded_at" in plan["quote"]:
        return False
    basis = plan["basis"]
    if not _in_window(plan["quote"], basis):
        plan["recorded_at"] = plan["created_at"]
        plan["created_at"] = stamp(basis["business_at"]).isoformat()
    for row in [plan["quote"], *plan["comparison"]["rows"]]:
        if row.get("quote_id"):
            project_old_quote(row, basis)
    return True


def sample_time(dispatch, product, step, settled):
    """Only for generated sample receipts. Settlement follows the last observation."""
    at = stamp(dispatch)
    if settled:
        last = datetime.fromisoformat(product["fixing_dates"][-1]).replace(hour=18, tzinfo=BEIJING)
        at = max(at, last)
    return (at + timedelta(milliseconds=100 * step)).isoformat()
