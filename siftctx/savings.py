"""The money figures shown in the dashboard, menu bar and `siftctx stats`.

* ``usd`` - what Siftctx saved at API prices, with repeated content priced at
  the provider's cache-read rate (what you would actually have been charged).
* ``month_estimate`` - the recent daily average times 30; None until there's a
  day of history.
* ``list_usd`` - every saved token at the full input price, ignoring caching
  discounts. An upper bound, not money taken off a bill; always shown
  labelled as such.

For subscription plans these are what the same tokens would cost on the API.
"""

from __future__ import annotations

import time

from siftctx import pricing
from siftctx.store import Store, default_store

DAY = 86400
ESTIMATE_DAYS = 7


def local_midnight(now: float) -> float:
    return time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))


def list_price_value(store: Store, since: float = 0.0) -> float:
    total = 0.0
    for model, saved in store.saved_by_model(since):
        price = pricing.price_for(model)
        if price:
            total += saved * price[0] / 1_000_000
    return total


def overview(store: Store | None = None, now: float | None = None) -> dict:
    store = store or default_store()
    now = time.time() if now is None else now
    first = store.first_request_ts()
    usd, saved = store.money_totals(0.0)
    usd_today, saved_today = store.money_totals(local_midnight(now))
    # Average over the last 7 days, or since the first request if that's sooner.
    # No estimate until there's a day of history: minutes of use say little about a month.
    window_start = max(now - ESTIMATE_DAYS * DAY, first or now)
    days = (now - window_start) / DAY
    month = None
    if first is not None and days >= 1:
        month = round(store.money_totals(window_start)[0] / days * 30, 2)
    return {
        "usd": round(usd, 4),
        "usd_today": round(usd_today, 4),
        "tokens_saved": saved,
        "tokens_saved_today": saved_today,
        "since": first,
        "month_estimate": month,
        "estimate_days": round(min(days, ESTIMATE_DAYS), 1),
        "list_usd": round(list_price_value(store), 2),
    }
