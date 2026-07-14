"""quant_engine.market — optional, self-healing market-context enrichment (Phase E2).

Fear & Greed index, Binance funding-rate/open-interest, and CoinGecko global
market stats. Every client here returns ``None`` (and logs a warning) on any
failure instead of raising — these are narrative context for the LLM analyst
and the UI, never a dependency of the deterministic scoring core.
"""
