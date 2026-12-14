"""Estimate the dollars Siftctx saved, at API list prices.

Most of what Siftctx removes is resent on every turn, and on later turns the
provider usually serves it from its prompt cache at a fraction of the input
price. So a saving is priced at the full input rate only the first time a
result is compressed, and at the cache-read rate when it repeats.

Built-in prices cover Claude models (Anthropic first-party API, USD per
million tokens). Add or override prices in config.toml:

    [pricing]
    "gpt-5" = [1.25, 0.125]      # model name contains this: [input, cache read]

For subscription plans (Claude Pro/Max, ChatGPT, Copilot) these are what the
same tokens would cost on the API, not money you were billed.
"""

from __future__ import annotations

from siftctx import config

# substring of the model id -> (input $/1M, cache read $/1M)
CLAUDE_PRICES: dict[str, tuple[float, float]] = {
    "fable-5-2": (8.00, 0.20),
    "mythos-5-2": (8.00, 0.20),
    "fable-5-1": (10.00, 1.00),
    "mythos-5-1": (10.00, 1.00),
    "fable-5": (10.00, 1.00),
    "opus-5-5": (4.00, 0.20),
    "opus-5": (5.00, 0.50),
    "opus-4-8": (5.00, 0.50),
    "opus-4-7": (5.00, 0.50),
    "opus-4-6": (5.00, 0.50),
    "sonnet-5-5": (2.00, 0.10),
    "sonnet-5": (2.00, 0.20),
    "sonnet-4-6": (3.00, 0.30),
    "haiku-5-5": (0.10, 0.01),
    "haiku-4-5": (1.00, 0.10),
}


def _table(cfg: config.Config | None = None) -> list[tuple[str, tuple[float, float]]]:
    cfg = cfg or config.current()
    table = dict(CLAUDE_PRICES)
    for key, value in (cfg.data.get("pricing") or {}).items():
        try:
            if isinstance(value, (int, float)):
                table[key.lower()] = (float(value), float(value) * 0.1)
            else:
                table[key.lower()] = (float(value[0]), float(value[1]))
        except (TypeError, ValueError, IndexError):
            continue
    # Longest key first, so "opus-5-5" wins over "opus-5".
    return sorted(table.items(), key=lambda kv: len(kv[0]), reverse=True)


def price_for(model: str, cfg: config.Config | None = None) -> tuple[float, float] | None:
    name = (model or "").lower().replace(".", "-")
    if not name:
        return None
    for key, price in _table(cfg):
        if key.replace(".", "-") in name:
            return price
    return None


def dollars_saved(
    model: str, fresh_tokens: int, repeat_tokens: int, cfg: config.Config | None = None
) -> float | None:
    """Estimated USD saved, or None when the model has no known price."""
    price = price_for(model, cfg)
    if price is None:
        return None
    input_rate, cache_rate = price
    return (max(fresh_tokens, 0) * input_rate + max(repeat_tokens, 0) * cache_rate) / 1_000_000


def money(value: float | None) -> str:
    if value is None:
        return "–"
    if value < 0.01:
        return "<$0.01" if value > 0 else "$0.00"
    if value < 100:
        return f"${value:,.2f}"
    return f"${value:,.0f}"
