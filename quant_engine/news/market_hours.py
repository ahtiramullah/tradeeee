"""US market-hours awareness (Master Plan §22.5).

bStock prices can be stale or diverged from the underlying while the real
exchange is closed — this is the flag downstream alerts use to add that
caveat, never to treat closed-hours price action as confirmation.

Documented simplification: US market holidays are NOT modeled (a known PoC
gap, not a silent inaccuracy) — only the Mon-Fri 9:30-16:00 America/New_York
session is checked. A holiday will incorrectly read as "open" until this is
extended with a real holiday calendar.
"""
from __future__ import annotations

from datetime import datetime, time as dt_time
from typing import Optional
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")
_OPEN = dt_time(9, 30)
_CLOSE = dt_time(16, 0)


def is_market_open(now: Optional[datetime] = None) -> bool:
    now = now.astimezone(_NY) if now is not None else datetime.now(_NY)
    if now.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    return _OPEN <= now.time() < _CLOSE
