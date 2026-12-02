"""Whether the running case has already been closed by an approved settlement.

The closure is not a separate record: an approved settlement receipt is written
exactly once per turn, so a receipt whose proposal carries ``ending_flag`` is both
the fact and its own idempotency guard.
"""


def closed_turn(events):
    """Return the turn id of the closing receipt, or None."""
    for row in events:
        payload = row.payload if isinstance(row.payload, dict) else None
        if not payload or payload.get("record_type") != "settlement_receipt":
            continue
        if payload.get("proposal", {}).get("ending_flag"):
            return payload.get("turn_id")
    return None


def case_closed(work, session_id, limit=400):
    return closed_turn(work.events.recent(session_id, limit=limit)) is not None
