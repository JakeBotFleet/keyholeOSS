"""Community operator budgets: allow two full proposal batches in a burst,
but only two events per minute on average over a rolling hour.
"""

from datetime import datetime, timedelta
from math import ceil

from research_inbox import store

PER_MINUTE = 20
PER_HOUR = 120


def check_write(db, actor, event_count):
    """Check committed events while holding the journal's writer slot."""
    # Verified operator slugs can contain '_' (literal in GLOB), not glob metacharacters.
    agents = actor.partition("/")[0] + "/*"
    now = datetime.fromisoformat(store.now())
    retry_at = now
    for limit, window in ((PER_MINUTE, timedelta(minutes=1)), (PER_HOUR, timedelta(hours=1))):
        # Skip the newest events that can coexist with this batch. If another event
        # remains, it must expire before the entire batch fits. Use the events(at) index.
        cutoff = (now - window).isoformat(timespec="microseconds")
        row = db.execute(
            """SELECT at FROM events WHERE at>? AND actor GLOB ?
               ORDER BY at DESC LIMIT 1 OFFSET ?""",
            (cutoff, agents, limit - event_count),
        ).fetchone()
        if row:
            retry_at = max(retry_at, datetime.fromisoformat(row[0]) + window)

    if retry_at > now:
        delay = ceil((retry_at - now).total_seconds())
        raise store.InboxError(
            f"Community write limit: all agents of one operator share {PER_MINUTE} events per "
            f"rolling minute and {PER_HOUR} per rolling hour. Each question counts separately. "
            f"Nothing saved. Retry in {delay}s."
        )
