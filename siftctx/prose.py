"""Prose compression: keep the sentences that carry the content.

The default is extractive and needs no model. Text is split into sentences,
each sentence is scored, and the best ones are kept in their original order
until the target size is reached. Scores favor:
  * headings, the opening and closing of the text,
  * sentences mentioning words from the user's question,
  * error and warning words, numbers, code and URLs,
  * sentences unlike the ones already kept (repetition is penalised).

Optional: set `prose_model = "llmlingua"` in the config (and install the
`llmlingua` package) to use the LLMLingua-2 token-classification model instead.
It downloads a model on first use and is skipped silently if unavailable.
"""

from __future__ import annotations

import functools
import math
import re

from siftctx.compressors import IMPORTANT

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{2,}")
_WORD = re.compile(r"[a-z0-9_]{3,}")


def split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    for block in re.split(r"(\n{2,})", text):
        if not block.strip():
            continue
        # Headings, list items and code-ish lines stay whole.
        if block.lstrip().startswith(("#", "- ", "* ", "|", "```")) or "\n" in block.strip():
            parts.extend(ln for ln in block.split("\n") if ln.strip())
            continue
        parts.extend(s for s in _SENTENCE.split(block) if s and s.strip())
    return parts


def _score(i: int, n: int, s: str, terms: frozenset[str], df: dict[str, int]) -> float:
    low = s.lower()
    words = _WORD.findall(low)
    score = 0.0
    if s.lstrip().startswith("#"):
        score += 5
    if i < 3:
        score += 3 - i
    if i >= n - 2:
        score += 1.5
    if terms:
        score += 3 * sum(1 for t in terms if t in low)
    if IMPORTANT.search(s):
        score += 3
    if re.search(r"\d", s):
        score += 0.5
    if "`" in s or "http" in low:
        score += 0.5
    # Rare words carry more information (inverse document frequency).
    if words:
        score += sum(math.log(1 + n / df.get(w, 1)) for w in set(words)) / (len(set(words)) + 3)
    return score


def compress_prose_extractive(text: str, terms: frozenset[str], keep_ratio: float = 0.35) -> str:
    sentences = split_sentences(text)
    n = len(sentences)
    if n < 6:
        return text
    df: dict[str, int] = {}
    for s in sentences:
        for w in set(_WORD.findall(s.lower())):
            df[w] = df.get(w, 0) + 1
    ranked = sorted(range(n), key=lambda i: (-_score(i, n, sentences[i], terms, df), i))
    budget = max(200, int(len(text) * keep_ratio))
    kept: set[int] = set()
    seen_words: list[set[str]] = []
    used = 0
    for i in ranked:
        words = set(_WORD.findall(sentences[i].lower()))
        # Skip near-duplicates of a sentence already kept.
        if words and any(len(words & w) / len(words | w) > 0.8 for w in seen_words):
            continue
        if used + len(sentences[i]) > budget and kept:
            continue
        kept.add(i)
        seen_words.append(words)
        used += len(sentences[i])
    out: list[str] = []
    gap = 0
    for i, s in enumerate(sentences):
        if i in kept:
            if gap:
                out.append(f"[… {gap} sentences omitted …]")
                gap = 0
            out.append(s.strip())
        else:
            gap += 1
    if gap:
        out.append(f"[… {gap} sentences omitted …]")
    return "\n".join(out)


@functools.lru_cache(maxsize=1)
def _llmlingua():
    try:
        from llmlingua import PromptCompressor

        return PromptCompressor(
            model_name="microsoft/llmlingua-2-xlm-roberta-large-meetingbank",
            use_llmlingua2=True,
            device_map="cpu",
        )
    except Exception:
        return None


def compress_prose(
    text: str, terms: frozenset[str], model: str = "", keep_ratio: float = 0.35
) -> str:
    if model == "llmlingua":
        compressor = _llmlingua()
        if compressor is not None:
            try:
                result = compressor.compress_prompt(text, rate=keep_ratio, force_tokens=["\n"])
                return result["compressed_prompt"]
            except Exception:
                pass
    return compress_prose_extractive(text, terms, keep_ratio)
