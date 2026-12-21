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
    return closing_receipt(work, session_id, limit=limit) is not None


def closing_receipt(work, session_id, *, limit=400):
    """Read committed facts in pages; closure cannot expire out of a recent window."""
    if type(limit) is not int or not 1 <= limit <= 400:
        raise ValueError('invalid closure read page size')
    after = 0
    while True:
        page = work.events.list(session_id, after_sequence=after, limit=limit)
        for row in page:
            if closed_turn((row,)) is not None:
                return row
        if len(page) < limit:
            return None
        after = page[-1].sequence


def case_status_in(work, session_id):
    """Public lifecycle only; no receipt, other player's turn or ending material."""
    from src_test.domain.game.gameplay import CaseStatusView
    from src_test.service.job_service import job_id
    receipt = closing_receipt(work, session_id)
    if receipt is None:
        return CaseStatusView(status='open')
    publication = work.jobs.get(session_id, job_id(session_id, receipt.payload['turn_id'], 'publication'))
    return CaseStatusView(status='closed' if publication and publication.status == 'succeeded' else 'closing')
