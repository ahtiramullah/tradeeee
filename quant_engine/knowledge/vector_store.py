"""LanceDB vector store for clean coin news (CLAUDE.md Phase B2).

Embedded, on-disk, no server — mirrors the local-SQLite ethos of the data layer.
Rows are deduped by a content hash (``id = sha256(symbol + text)``) so re-ingesting
the same article is a no-op, extending the engine's "no duplicate data" guarantee
to the knowledge base.
"""
from __future__ import annotations

import hashlib
from typing import Any, Optional

from .embed import Embedder, get_embedder

# Fields stored per news chunk.
_FIELDS = ["id", "symbol", "source", "url", "published_at", "kind", "text"]


def content_id(symbol: str, text: str) -> str:
    h = hashlib.sha256()
    h.update(symbol.encode("utf-8"))
    h.update(b"\x00")
    h.update(text.encode("utf-8"))
    return h.hexdigest()


class KnowledgeStore:
    """Thin LanceDB wrapper. Takes an explicit embedder (injectable for tests)."""

    def __init__(self, config: dict[str, Any], embedder: Optional[Embedder] = None):
        import lancedb

        kc = config["knowledge"]
        self.table_name = kc["table"]
        self._db = lancedb.connect(kc["db_path"])
        self._config = config
        # Embedder is loaded lazily: count()/table checks don't need it, so a
        # health check can inspect the store without paying model-load cost.
        self._embedder = embedder

    def _emb(self) -> Embedder:
        if self._embedder is None:
            self._embedder = get_embedder(self._config)
        return self._embedder

    # -- writes ------------------------------------------------------------
    def upsert(self, records: list[dict[str, Any]]) -> int:
        """Insert news chunks, skipping ones already present. Returns rows added.

        Each record needs ``symbol`` and ``text``; ``source``/``url``/
        ``published_at``/``kind`` are optional metadata.
        """
        rows = []
        seen: set[str] = set()
        for r in records:
            symbol = r["symbol"]
            text = (r.get("text") or "").strip()
            if not text:
                continue
            rid = content_id(symbol, text)
            if rid in seen:
                continue  # de-dup within this batch too
            seen.add(rid)
            rows.append({
                "id": rid,
                "symbol": symbol,
                "source": r.get("source") or "",
                "url": r.get("url") or "",
                "published_at": r.get("published_at") or "",
                "kind": r.get("kind") or "news",
                "text": text,
            })
        if not rows:
            return 0

        vectors = self._emb().embed([row["text"] for row in rows])
        for row, vec in zip(rows, vectors):
            row["vector"] = vec

        if self.table_name not in self._db.table_names():
            self._db.create_table(self.table_name, data=rows)
            return len(rows)

        table = self._db.open_table(self.table_name)
        before = table.count_rows()
        # merge_insert on id: only rows whose id doesn't already exist are added.
        (
            table.merge_insert("id")
            .when_not_matched_insert_all()
            .execute(rows)
        )
        return table.count_rows() - before  # true number of new rows

    # -- reads -------------------------------------------------------------
    def count(self, symbol: Optional[str] = None) -> int:
        if self.table_name not in self._db.table_names():
            return 0
        table = self._db.open_table(self.table_name)
        if symbol is None:
            return table.count_rows()
        return table.count_rows(filter=f"symbol = '{symbol}'")

    def query(self, symbol: str, query_text: str, k: int) -> list[dict[str, Any]]:
        """Return up to k most-relevant news chunks for a symbol."""
        if self.table_name not in self._db.table_names():
            return []
        table = self._db.open_table(self.table_name)
        qvec = self._emb().embed([query_text])[0]
        try:
            res = (
                table.search(qvec)
                .where(f"symbol = '{symbol}'", prefilter=True)
                .limit(k)
                .to_list()
            )
        except Exception:
            return []
        return [{f: row.get(f) for f in _FIELDS} for row in res]


def retrieve_context(symbol: str, config: dict[str, Any]) -> list[str]:
    """Convenience for the advisor: top-K news texts for a symbol (or [])."""
    k = config["knowledge"]["retrieval"]["top_k"]
    store = KnowledgeStore(config)
    rows = store.query(symbol, f"{symbol} latest news, catalysts, and risks", k)
    return [r["text"] for r in rows if r.get("text")]
