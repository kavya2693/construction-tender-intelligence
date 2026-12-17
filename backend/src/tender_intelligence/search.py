"""Hybrid retrieval over one tender's active documents.

Keyword retrieval (BM25) always runs. Vector retrieval uses a small local static-embedding model
with a FAISS inner-product index when the model files are present on disk; otherwise results are
keyword-only and the response says so. Nothing is sent to a hosted service.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from rank_bm25 import BM25Okapi

from .settings import get_settings

TOKEN = re.compile(r"[a-z0-9]+(?:[.,/][a-z0-9]+)*")


def tokenize(text: str) -> list[str]:
    return TOKEN.findall(text.lower())


@dataclass
class Chunk:
    chunk_id: int
    document_id: str
    filename: str
    supplier: str | None
    doc_type: str
    kind: str
    locator: dict[str, Any]
    text: str


@lru_cache(maxsize=1)
def _model() -> Any | None:
    path = get_settings().embedding_model_dir
    if not (path / "model.safetensors").exists():
        return None
    try:
        from model2vec import StaticModel

        return StaticModel.from_pretrained(str(path))
    except (OSError, ValueError, ImportError):
        return None


def embeddings_available() -> bool:
    return _model() is not None


class TenderIndex:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self.bm25 = BM25Okapi([tokenize(c.text) or ["_"] for c in chunks]) if chunks else None
        self.faiss_index: Any = None
        m = _model()
        if m is not None and chunks:
            import faiss

            vecs = np.asarray(m.encode([c.text[:2000] for c in chunks]), dtype="float32")
            faiss.normalize_L2(vecs)
            self.faiss_index = faiss.IndexFlatIP(vecs.shape[1])
            self.faiss_index.add(vecs)

    @property
    def mode(self) -> str:
        return "hybrid" if self.faiss_index is not None else "keyword"

    def search(self, query: str, k: int = 8, supplier: str | None = None, doc_types: list[str] | None = None) -> list[tuple[Chunk, float]]:
        if not self.chunks or self.bm25 is None:
            return []
        allowed = [i for i, c in enumerate(self.chunks) if (supplier is None or c.supplier == supplier) and (not doc_types or c.doc_type in doc_types)]
        if not allowed:
            return []
        scores = self.bm25.get_scores(tokenize(query))
        kw_rank = sorted(allowed, key=lambda i: -scores[i])[: max(k * 4, 20)]
        fused: dict[int, float] = {}
        for r, i in enumerate(kw_rank):
            if scores[i] > 0:
                fused[i] = fused.get(i, 0.0) + 1.0 / (60 + r)
        if self.faiss_index is not None:
            import faiss

            q = np.asarray(_model().encode([query]), dtype="float32")  # type: ignore[union-attr]
            faiss.normalize_L2(q)
            _, idx = self.faiss_index.search(q, min(len(self.chunks), max(k * 8, 40)))
            allowed_set = set(allowed)
            vr = [i for i in idx[0] if i in allowed_set]
            for r, i in enumerate(vr[: k * 4]):
                fused[int(i)] = fused.get(int(i), 0.0) + 1.0 / (60 + r)
        top = sorted(fused.items(), key=lambda x: -x[1])[:k]
        return [(self.chunks[i], round(s, 5)) for i, s in top]


_indexes: dict[tuple[str, int], TenderIndex] = {}
_lock = threading.Lock()


def build_chunks(rows: list[dict[str, Any]]) -> list[Chunk]:
    """rows: segment dicts with document metadata. Long segments are split into paragraphs."""
    chunks: list[Chunk] = []
    for r in rows:
        text = r["text"] or ""
        parts = [text] if len(text) <= 1200 else [p for p in re.split(r"\n(?=\S)", text) if p.strip()]
        buf = ""
        for p in parts:
            if len(buf) + len(p) > 1200 and buf:
                chunks.append(Chunk(len(chunks), r["document_id"], r["filename"], r["supplier"], r["doc_type"], r["kind"], r["locator"], buf))
                buf = ""
            buf += ("\n" if buf else "") + p
        if buf.strip():
            chunks.append(Chunk(len(chunks), r["document_id"], r["filename"], r["supplier"], r["doc_type"], r["kind"], r["locator"], buf))
    return chunks


def get_index(tender_id: str, version: int, loader: Any) -> TenderIndex:
    key = (tender_id, version)
    with _lock:
        if key in _indexes:
            return _indexes[key]
    idx = TenderIndex(build_chunks(loader()))
    with _lock:
        for k in [k for k in _indexes if k[0] == tender_id]:
            del _indexes[k]
        _indexes[key] = idx
    return idx
