"""Search inside stored originals: BM25 ranking, optional embeddings.

`best_windows(text, query)` splits a stored original into small line windows,
ranks them against the query and returns the best ones in document order.
BM25 (keyword relevance) is the default and needs nothing extra. With the
`embeddings` extra installed and `embeddings = true` in the config, windows are
ranked by semantic similarity (fastembed, a small local ONNX model) instead.
"""

from __future__ import annotations

import functools
import math
import re
from collections import Counter

_TOKEN = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1]


def windows(lines: list[str], size: int = 5, step: int = 3) -> list[tuple[int, int]]:
    if not lines:
        return []
    out = []
    for start in range(0, max(1, len(lines) - size + 1), step):
        out.append((start, min(len(lines), start + size)))
    if out[-1][1] < len(lines):
        out.append((max(0, len(lines) - size), len(lines)))
    return out


def bm25_scores(docs: list[list[str]], query: list[str], k1=1.5, b=0.75) -> list[float]:
    n = len(docs)
    avg = sum(len(d) for d in docs) / n if n else 0
    df = Counter()
    for d in docs:
        df.update(set(d))
    scores = []
    for d in docs:
        tf = Counter(d)
        s = 0.0
        for q in query:
            if q not in tf:
                continue
            idf = math.log(1 + (n - df[q] + 0.5) / (df[q] + 0.5))
            s += idf * tf[q] * (k1 + 1) / (tf[q] + k1 * (1 - b + b * len(d) / (avg or 1)))
        scores.append(s)
    return scores


@functools.lru_cache(maxsize=1)
def _embedder():
    try:
        from fastembed import TextEmbedding

        return TextEmbedding("BAAI/bge-small-en-v1.5")
    except Exception:
        return None


def _embedding_scores(texts: list[str], query: str) -> list[float] | None:
    model = _embedder()
    if model is None:
        return None
    vecs = list(model.embed([query] + texts))
    q = vecs[0]
    qn = math.sqrt(sum(x * x for x in q)) or 1.0
    out = []
    for v in vecs[1:]:
        vn = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append(sum(a * b for a, b in zip(q, v, strict=False)) / (qn * vn))
    return out


def best_windows(
    text: str, query: str, top_k: int = 8, use_embeddings: bool = False
) -> list[tuple[int, int]]:
    """Return up to `top_k` (start, end) line ranges, merged and in document order."""
    lines = text.splitlines()
    spans = windows(lines)
    chunks = ["\n".join(lines[a:b]) for a, b in spans]
    scores = None
    if use_embeddings:
        scores = _embedding_scores(chunks, query)
    if scores is None:
        q = tokenize(query)
        scores = bm25_scores([tokenize(c) for c in chunks], q)
        if not any(scores):
            return []
    ranked = sorted(range(len(spans)), key=lambda i: (-scores[i], i))[:top_k]
    picked = sorted(spans[i] for i in ranked if scores[i] > 0)
    merged: list[tuple[int, int]] = []
    for a, b in picked:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged
