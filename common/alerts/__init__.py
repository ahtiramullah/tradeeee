"""Channel-separated alert router (Master Plan Phase 11).

Shared by both tracks: the crypto engine (``confluence``, ``whale_instant``
kinds) and the stocks/news engine (``news_pressure``, ``upcoming_event``,
``second_order`` kinds). Every alert is persisted immutably in the ``alerts``
table before any sink fires, so "what fired last week" is always answerable —
unlike the old macOS-popup-only path, which fired and forgot.
"""
from .router import Alert, route
from .store import AlertStore

__all__ = ["Alert", "route", "AlertStore"]
