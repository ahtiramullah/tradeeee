"""Phase N5: US market-hours check (documented simplification: no holiday calendar)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from quant_engine.news.market_hours import is_market_open

NY = ZoneInfo("America/New_York")


def test_open_during_regular_session():
    # Wednesday 2026-07-15, 11:00 ET — well within 9:30-16:00.
    assert is_market_open(datetime(2026, 7, 15, 11, 0, tzinfo=NY)) is True


def test_closed_before_open():
    assert is_market_open(datetime(2026, 7, 15, 9, 0, tzinfo=NY)) is False


def test_closed_after_close():
    assert is_market_open(datetime(2026, 7, 15, 16, 30, tzinfo=NY)) is False


def test_closed_on_saturday():
    # 2026-07-18 is a Saturday.
    assert is_market_open(datetime(2026, 7, 18, 11, 0, tzinfo=NY)) is False


def test_closed_on_sunday():
    # 2026-07-19 is a Sunday.
    assert is_market_open(datetime(2026, 7, 19, 11, 0, tzinfo=NY)) is False


def test_converts_from_other_timezones():
    # 15:00 UTC = 11:00 ET during EDT (summer) -> open.
    utc_time = datetime(2026, 7, 15, 15, 0, tzinfo=ZoneInfo("UTC"))
    assert is_market_open(utc_time) is True


def test_exactly_at_open_boundary_is_open():
    assert is_market_open(datetime(2026, 7, 15, 9, 30, tzinfo=NY)) is True


def test_exactly_at_close_boundary_is_closed():
    assert is_market_open(datetime(2026, 7, 15, 16, 0, tzinfo=NY)) is False
