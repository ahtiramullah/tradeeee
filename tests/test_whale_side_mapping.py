"""Phase F: the isBuyerMaker -> side mapping, explicit and dedicated.

This is the classic aggTrade gotcha: get it backwards and every whale_pressure
sign flips silently. Pin both directions with real Binance field semantics.
"""
from __future__ import annotations

from quant_engine.whales.pressure import classify_side


def test_buyer_maker_true_means_taker_sold():
    # Buyer posted the resting (maker) order -> the aggressor (taker) sold.
    assert classify_side(is_buyer_maker=True) == "sell"


def test_buyer_maker_false_means_taker_bought():
    # Seller posted the resting (maker) order -> the aggressor (taker) bought.
    assert classify_side(is_buyer_maker=False) == "buy"
