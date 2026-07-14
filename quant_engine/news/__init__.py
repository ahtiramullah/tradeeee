"""bStocks news-intelligence track (Master Plan Phases 8-10).

Sibling subpackage to ``quant_engine.whales`` (same call: share ``Store``,
``HealthRegistry``, ``logger``, config rather than a standalone package —
see the plan's "Key reuse decisions" for the full rationale). Ingests RSS
news + a scheduled-events calendar for a configured universe of Binance
tokenized stocks, scores each symbol with a decayed ``news_pressure``, and
never touches the crypto quant core.
"""
