"""Read-only, version-bound availability mapping for legacy market snapshots."""

import json
from contextlib import closing

from app.platform import catalog_store, store


def _needs_mapping(bar):
    return (
        isinstance(bar, dict)
        and bar.get("source_published_at") is None
        and bar.get("publication_time_precision") is None
        and bar.get("source_version")
        and bar.get("seed_batch")
        and bar.get("id")
    )


def apply_times(conn, bars):
    """Use explicit legacy mappings only. Never mutate source data or newer releases."""
    if not any(_needs_mapping(bar) for bar in bars):
        return bars
    row = conn.execute(
        "SELECT payload FROM research_objects WHERE kind=? AND id=?",
        ("v8_availability", "AVAILABILITY-CORN-20261029"),
    ).fetchone()
    if not row:
        return bars
    mapping = json.loads(row["payload"])
    result = []
    for bar in bars:
        if _needs_mapping(bar):
            times = mapping["entries"].get(bar["id"])
            if times and all(
                bar.get(key) == times[key]
                for key in (
                    "ticker",
                    "trade_date",
                    "source_version",
                    "seed_batch",
                    "first_seen_at",
                    "settle_price",
                    "close_price",
                )
            ):
                bar = {
                    **bar,
                    "source_published_at": times["published_at"],
                    "first_seen_at": times["available_at"],
                    "availability_basis": mapping["basis"],
                }
        result.append(bar)
    return result


def market_history(ticker):
    bars = catalog_store.market_history(ticker)
    if not any(_needs_mapping(bar) for bar in bars):
        return bars
    with closing(store.connect()) as conn:
        return apply_times(conn, bars)
