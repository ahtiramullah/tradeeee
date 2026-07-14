"""CLI: dump a PNG of price with S/R zones + swings for manual review (Phase 2).

Usage:
    python scripts/plot_structure.py --symbol BTCUSDT --timeframe 1h
Writes out/<symbol>_<timeframe>_structure.png (CLAUDE.md Phase 2 acceptance).
"""
from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # headless
import matplotlib.pyplot as plt  # noqa: E402

from quant_engine import load_config  # noqa: E402
from quant_engine.data.store import Store  # noqa: E402
from quant_engine.indicators.compute import compute_indicators  # noqa: E402
from quant_engine.scoring.confluence import build_structure_context  # noqa: E402
from quant_engine.structure.swings import detect_swings, swings_confirmed_by  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plot price + S/R zones")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--config", default=None)
    parser.add_argument("--out-dir", default="out")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    store = Store(config["data"]["db_path"])
    df = store.load_df(args.symbol, args.timeframe)
    if df.empty:
        print(f"no data for {args.symbol}/{args.timeframe}; run fetch_history first")
        return 1

    ind = compute_indicators(df, config)
    ctx = build_structure_context(ind, config, at=-1)
    swings = swings_confirmed_by(detect_swings(ind, config), as_of_index=len(ind) - 1)

    fig, ax = plt.subplots(figsize=(14, 7))
    ax.plot(ind.index, ind["close"], color="#1f77b4", lw=1.0, label="close")

    for z in ctx.zones:
        color = "#2ca02c" if (ctx.support and z.center == ctx.support.center) else (
            "#d62728" if (ctx.resistance and z.center == ctx.resistance.center)
            else "#7f7f7f"
        )
        ax.axhspan(z.low, z.high, color=color, alpha=0.12)
        ax.axhline(z.center, color=color, lw=0.8, alpha=0.6)
        ax.annotate(f"{z.center:.0f} (×{z.touches})", xy=(ind.index[0], z.center),
                    fontsize=8, color=color, va="bottom")

    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    if highs:
        ax.scatter([s.timestamp for s in highs], [s.price for s in highs],
                   marker="v", color="#d62728", s=25, label="swing high", zorder=5)
    if lows:
        ax.scatter([s.timestamp for s in lows], [s.price for s in lows],
                   marker="^", color="#2ca02c", s=25, label="swing low", zorder=5)

    ax.set_title(f"{args.symbol} {args.timeframe} — price + S/R zones "
                 f"({len(ctx.zones)} zones, {len(swings)} confirmed swings)")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.2)
    fig.tight_layout()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{args.symbol}_{args.timeframe}_structure.png"
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    print(f"wrote {out_path}  ({len(ctx.zones)} zones, {len(swings)} swings)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
