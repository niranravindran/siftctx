"""Money figures: all-time total, monthly estimate and the list-price upper bound."""

from __future__ import annotations

from siftctx import savings, tray
from siftctx.pipeline import CompressResult
from siftctx.store import Store

DAY = savings.DAY


def _log(store, ts, saved, usd, model="claude-sonnet-4-6"):
    r = CompressResult(messages=[], items=[], tokens_before=saved * 2, tokens_after=saved)
    store.record("claude", "anthropic", model, r, usd_saved=usd)
    store.execute(
        "UPDATE request_log SET ts = ? WHERE ts = (SELECT MAX(ts) FROM request_log)", (ts,)
    )


def test_overview_totals_and_estimate(tmp_path):
    store = Store(tmp_path / "s.db")
    now = 100 * DAY
    _log(store, now - 30 * DAY, 1_000_000, 5.0)  # old: counts all-time, not the estimate
    _log(store, now - 3 * DAY, 1_000_000, 0.7)
    _log(store, now - 1 * DAY, 1_000_000, 0.7)
    m = savings.overview(store, now)
    assert m["usd"] == 6.4
    assert m["month_estimate"] == round(1.4 / 7 * 30, 2)
    assert m["estimate_days"] == 7
    # 3M tokens at Sonnet 4.6's $3/M input, no cache discount.
    assert m["list_usd"] == 9.0
    assert m["list_usd"] >= m["usd"]
    assert m["since"] == now - 30 * DAY


def test_estimate_uses_days_since_install_when_new(tmp_path):
    store = Store(tmp_path / "s.db")
    now = 100 * DAY
    _log(store, now - 2 * DAY, 1000, 2.0)
    m = savings.overview(store, now)
    assert m["estimate_days"] == 2 and m["month_estimate"] == 30.0


def test_no_estimate_before_a_day_of_history(tmp_path):
    store = Store(tmp_path / "s.db")
    now = 100 * DAY
    _log(store, now - 600, 1000, 1.0)  # ten minutes of use
    m = savings.overview(store, now)
    assert m["month_estimate"] is None and m["usd"] == 1.0


def test_empty_store(tmp_path):
    m = savings.overview(Store(tmp_path / "s.db"))
    assert m["usd"] == 0 and m["month_estimate"] is None and m["list_usd"] == 0
    assert m["since"] is None


def test_unpriced_models_add_nothing_to_list_price(tmp_path):
    store = Store(tmp_path / "s.db")
    _log(store, 50 * DAY, 1_000_000, None, model="some-local-model")
    assert savings.list_price_value(store) == 0


def test_tray_leads_with_tokens_saved_today(monkeypatch, tmp_path):
    store = Store(tmp_path / "s.db")
    import time

    _log(store, time.time() - 3 * DAY, 1000, 12.0)
    monkeypatch.setattr("siftctx.store.default_store", lambda: store)
    _log(store, time.time(), 2_500_000, 1.0)
    short, lines = tray.summary_text()
    assert short == "2.5M tokens"
    assert lines[0] == "Tokens saved today: 2.5M"
    assert lines[1].startswith("Tokens saved, all time:")
    assert "$13.00 so far (est. at API prices)" in lines[2] and "a month" in lines[3]


def test_dashboard_api_and_stats_include_money(capsys):
    import json

    from siftctx.cli import main
    from tests.test_ux import _client

    data = _client().get("/siftctx/api/dashboard").json()
    assert set(data["money"]) >= {"usd", "usd_today", "month_estimate", "list_usd", "since"}
    main(["stats"])
    assert "money" in json.loads(capsys.readouterr().out)


def test_every_setting_has_a_group_and_help():
    from siftctx import dashboard_api

    for st in dashboard_api.current_settings()["settings"]:
        assert st["group"] in dashboard_api.GROUPS.values() and st["help"], st["key"]
