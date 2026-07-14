"""CLI: audit both knowledge bases — what is really stored, from where (Phase C1).

Usage:
    python scripts/kb_stats.py            # summary of both KBs
    python scripts/kb_stats.py --samples  # also print 3 sample news rows
"""
from __future__ import annotations

import argparse
import sqlite3
from collections import Counter

from quant_engine import load_config


def _news_stats(config, samples: bool) -> None:
    print("═══ KB-1: News knowledge (LanceDB vector DB) ═══")
    kc = config["knowledge"]
    try:
        import lancedb
        db = lancedb.connect(kc["db_path"])
        if kc["table"] not in db.table_names():
            print("  (empty — run: python scripts/ingest_news.py)")
            return
        t = db.open_table(kc["table"])
        rows = t.search().limit(100_000).to_list()
    except Exception as exc:  # noqa: BLE001
        print(f"  unavailable: {exc}")
        return

    print(f"  path: {kc['db_path']}   total docs: {len(rows)}")
    by_symbol = Counter(r["symbol"] for r in rows)
    print(f"  {'symbol':<10}{'docs':>6}  sources")
    for sym, n in sorted(by_symbol.items()):
        srcs = Counter(r["source"] for r in rows if r["symbol"] == sym)
        srcs_str = ", ".join(f"{s}:{c}" for s, c in srcs.most_common())
        print(f"  {sym:<10}{n:>6}  {srcs_str}")
    if samples and rows:
        print("\n  --- sample rows (asal data) ---")
        for r in rows[:3]:
            print(f"  • [{r['symbol']}] {r['text'][:90]}...")
            print(f"    {r['source']} | {r['published_at']} | {r['url'][:70]}")


def _klines_stats(config) -> None:
    print("\n═══ KB-2: Chart/graph knowledge (SQLite klines) ═══")
    db_path = config["data"]["db_path"]
    print(f"  path: {db_path}")
    try:
        con = sqlite3.connect(db_path)
        cur = con.execute(
            "SELECT symbol, timeframe, COUNT(*), "
            "datetime(MIN(open_time)/1000,'unixepoch'), "
            "datetime(MAX(open_time)/1000,'unixepoch') "
            "FROM klines GROUP BY symbol, timeframe ORDER BY symbol, timeframe"
        )
        rows = cur.fetchall()
    except sqlite3.Error as exc:
        print(f"  unavailable: {exc}")
        return
    if not rows:
        print("  (empty — run: python scripts/fetch_history.py)")
        return
    print(f"  {'symbol':<10}{'tf':<5}{'candles':>9}  range (UTC)")
    total = 0
    for sym, tf, n, lo, hi in rows:
        total += n
        print(f"  {sym:<10}{tf:<5}{n:>9}  {lo} → {hi}")
    print(f"  total candles: {total}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit both knowledge bases")
    parser.add_argument("--samples", action="store_true", help="print sample news rows")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    _news_stats(config, args.samples)
    _klines_stats(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
