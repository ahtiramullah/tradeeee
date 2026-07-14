"""Phase B2 tests: LanceDB vector store dedup + query (hermetic, stub embedder)."""
from __future__ import annotations

import copy
import hashlib

import pytest

from quant_engine.knowledge.vector_store import KnowledgeStore, content_id


class StubEmbedder:
    """Deterministic tiny embedding — no model download, hermetic."""
    dim = 8

    def embed(self, texts):
        out = []
        for t in texts:
            digest = hashlib.sha256(t.encode("utf-8")).digest()
            out.append([b / 255.0 for b in digest[: self.dim]])
        return out


@pytest.fixture
def kb_config(config, tmp_path):
    cfg = copy.deepcopy(config)
    cfg["knowledge"]["db_path"] = str(tmp_path / "kb.lancedb")
    return cfg


def _rec(symbol, text, url="http://x"):
    return {"symbol": symbol, "text": text, "url": url, "source": "test",
            "published_at": "2026-07-01", "kind": "news"}


def test_content_id_stable():
    a = content_id("BTCUSDT", "hello")
    b = content_id("BTCUSDT", "hello")
    c = content_id("ETHUSDT", "hello")
    assert a == b and a != c


def test_upsert_and_dedup(kb_config):
    ks = KnowledgeStore(kb_config, embedder=StubEmbedder())
    recs = [_rec("BTCUSDT", "Bitcoin rallies"), _rec("BTCUSDT", "ETF inflows rise")]
    assert ks.upsert(recs) == 2
    assert ks.count("BTCUSDT") == 2
    # Re-upserting the same content adds nothing.
    assert ks.upsert(recs) == 0
    assert ks.count("BTCUSDT") == 2
    # In-batch duplicates are collapsed too.
    assert ks.upsert([_rec("BTCUSDT", "same"), _rec("BTCUSDT", "same")]) == 1


def test_empty_text_skipped(kb_config):
    ks = KnowledgeStore(kb_config, embedder=StubEmbedder())
    assert ks.upsert([_rec("BTCUSDT", "   ")]) == 0
    assert ks.count() == 0


def test_query_filters_by_symbol(kb_config):
    ks = KnowledgeStore(kb_config, embedder=StubEmbedder())
    ks.upsert([_rec("BTCUSDT", "Bitcoin news one"), _rec("BTCUSDT", "Bitcoin news two")])
    ks.upsert([_rec("ETHUSDT", "Ethereum upgrade")])
    btc = ks.query("BTCUSDT", "bitcoin", k=5)
    assert btc and all(r["symbol"] == "BTCUSDT" for r in btc)
    eth = ks.query("ETHUSDT", "ethereum", k=5)
    assert len(eth) == 1 and eth[0]["symbol"] == "ETHUSDT"


def test_query_missing_table_returns_empty(kb_config):
    ks = KnowledgeStore(kb_config, embedder=StubEmbedder())
    assert ks.query("BTCUSDT", "anything", k=5) == []
    assert ks.count() == 0
