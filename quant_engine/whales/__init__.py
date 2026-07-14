"""quant_engine.whales — exchange-side whale-trade detection (Phase F).

Detection + logging + snapshot enrichment only. No execution logic reads this
data yet — the deterministic scoring core (snapshot.py, scoring/, backtest/)
is untouched by this package, by design.
"""
