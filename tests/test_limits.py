import json

import httpx

from siftctx import accounts, limits

HEADERS = {
    "anthropic-ratelimit-unified-status": "allowed",
    "anthropic-ratelimit-unified-5h-utilization": "0.7",
    "anthropic-ratelimit-unified-5h-reset": "2000",
    "anthropic-ratelimit-unified-5h-status": "allowed",
    "anthropic-ratelimit-unified-7d-utilization": "0.65",
    "anthropic-ratelimit-unified-7d-reset": "9000",
    "anthropic-ratelimit-unified-7d-status": "allowed",
    "x-other": "ignored",
}


def test_parse_reads_both_windows():
    got = limits.parse(HEADERS)
    assert got["status"] == "allowed"
    assert [(w["key"], w["used"], w["reset"]) for w in got["windows"]] == [
        ("5h", 0.7, 2000.0),
        ("7d", 0.65, 9000.0),
    ]
    assert limits.parse({"content-type": "application/json"}) is None


def test_record_keeps_only_limits_and_survives_restart(isolated_home):
    limits.record("claude:work", {**HEADERS, "authorization": "Bearer secret"}, now=1000)
    saved = (isolated_home / "limits.json").read_text()
    assert "secret" not in saved and "claude:work" in saved
    limits._latest = None  # a restarted proxy reads the file
    got = limits.latest("claude:work", now=1500)
    assert got["windows"][0]["used"] == 0.7 and got["seen"] == 1000


def test_window_past_its_reset_reads_as_unused():
    rejected = {
        **HEADERS,
        "anthropic-ratelimit-unified-status": "rejected",
        "anthropic-ratelimit-unified-5h-utilization": "1.0",
        "anthropic-ratelimit-unified-5h-status": "rejected",
        "anthropic-ratelimit-unified-representative-claim": "five_hour",
    }
    limits.record("claude", rejected, now=1000)
    assert limits.latest("claude", now=1500)["status"] == "rejected"
    later = limits.latest("claude", now=2500)
    assert later["windows"][0]["used"] == 0 and later["windows"][0]["expired"]
    assert later["status"] == "allowed"
    assert later["windows"][1]["used"] == 0.65


def test_proxy_records_limits_per_account():
    from starlette.testclient import TestClient

    from siftctx.proxy import build_app
    from siftctx.store import default_store

    future = {**HEADERS, "anthropic-ratelimit-unified-7d-reset": "4000000000"}

    def upstream(request):
        return httpx.Response(200, headers=future, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    c = TestClient(app, base_url="http://127.0.0.1")
    c.post(
        "/v1/messages",
        json={"model": "m", "messages": []},
        headers={"user-agent": "claude-cli/2", "x-siftctx-profile": "work"},
    )
    assert limits.latest("claude:work")["windows"][1]["used"] == 0.65
    assert limits.latest("claude") is None


def test_login_info_reads_the_accounts_own_email(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "me@example.com", "organizationName": "Me"}})
    )
    accounts.create("claude", "work")
    assert accounts.login_info("claude") == {
        "logged_in": True,
        "email": "me@example.com",
        "org": "Me",
    }
    assert accounts.login_info("claude", "work")["logged_in"] is False
    (tmp_path / ".claude-work" / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "work@example.com"}})
    )
    assert accounts.login_info("claude", "work")["email"] == "work@example.com"
    assert accounts.login_info("codex") is None


def test_weekly_limit_stays_reached_when_only_the_5h_window_resets():
    weekly = {
        **HEADERS,
        "anthropic-ratelimit-unified-status": "rejected",
        "anthropic-ratelimit-unified-representative-claim": "seven_day",
        "anthropic-ratelimit-unified-7d-utilization": "1.0",
        "anthropic-ratelimit-unified-7d-status": "",
    }
    limits.record("claude", weekly, now=1000)
    got = limits.latest("claude", now=2500)  # 5h reset at 2000 has passed, 7d (9000) hasn't
    assert got["windows"][0]["expired"] and got["status"] == "rejected"
    assert got["windows"][1]["used"] == 1.0


def test_busy_account_is_still_saved_every_five_minutes(isolated_home):
    for t in range(1000, 3000, 100):
        limits.record("claude", HEADERS, now=t)
    saved = json.loads((isolated_home / "limits.json").read_text())
    assert saved["claude"]["seen"] >= 2900 - 300


def test_save_keeps_what_another_proxy_wrote(isolated_home):
    limits.record("claude:work", HEADERS, now=1000)
    other = json.loads((isolated_home / "limits.json").read_text())
    other["claude:home"] = {**other["claude:work"], "seen": 1200}
    (isolated_home / "limits.json").write_text(json.dumps(other))
    limits.record("claude", HEADERS, now=1300)
    saved = json.loads((isolated_home / "limits.json").read_text())
    assert set(saved) == {"claude", "claude:work", "claude:home"}
    assert not list(isolated_home.glob("*.tmp"))


def test_odd_login_files_never_break_the_accounts_page(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": "x"}))
    assert accounts.login_info("claude") == {"logged_in": False, "email": None, "org": None}
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": 5}}))
    assert accounts.login_info("claude")["email"] is None


def test_accounts_api_refuses_network_clients_even_with_a_local_host_header():
    from starlette.testclient import TestClient

    from siftctx.proxy import build_app
    from siftctx.store import default_store

    app = build_app(
        store=default_store(), transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    remote = TestClient(app, base_url="http://127.0.0.1:8787", client=("10.0.0.5", 1234))
    assert remote.get("/siftctx/api/accounts").status_code == 403
    assert remote.get("/siftctx/api/dashboard").status_code == 200  # unchanged: host check only


# ---------------------------------------------------------------- alerts


def _headers(five, week, status="allowed", claim="five_hour", reset=4_000_000_000):
    p = "anthropic-ratelimit-unified-"
    return {
        f"{p}status": status,
        f"{p}representative-claim": claim,
        f"{p}5h-utilization": str(five),
        f"{p}5h-reset": str(reset),
        f"{p}7d-utilization": str(week),
        f"{p}7d-reset": str(reset),
    }


def test_alerts_at_80_and_95_percent_and_at_the_limit():
    from siftctx import limits

    limits.record("claude", _headers(0.5, 0.81), now=1000)
    limits.record("claude:work", _headers(0.96, 0.2), now=1000)
    limits.record("claude:personal", _headers(1.0, 0.3, status="rejected"), now=1000)
    got = limits.alerts(now=1000)
    assert [(a["label"], a["window"], a["level"]) for a in got] == [
        ("claude:personal", "5-hour", "limit"),
        ("claude:work", "5-hour", "high"),
        ("claude", "Weekly", "warn"),
    ]
    assert got[1]["account"] == "Claude Code · work"
    assert got[2]["account"] == "Claude Code (normal login)"
    title, body = limits.alert_text(got[0])
    assert "limit reached" in title and "Switch" in body


def test_no_alert_once_the_window_has_reset():
    from siftctx import limits

    limits.record("claude", _headers(0.97, 0.1, reset=2000), now=1000)
    assert limits.alerts(now=1500)
    assert limits.alerts(now=2500) == []


def test_each_alert_is_notified_once(monkeypatch):
    from siftctx import limits, notify

    sent = []
    monkeypatch.setattr(notify, "send", lambda t, b, icon=None: sent.append(t) or True)
    limits.record("claude", _headers(0.85, 0.1), now=1000)
    alerts = limits.alerts(now=1000)
    assert notify.limit_alerts(alerts) == 1
    assert notify.limit_alerts(alerts) == 0  # polled again: already told
    limits.record("claude", _headers(0.96, 0.1), now=1001)
    assert notify.limit_alerts(limits.alerts(now=1001)) == 1  # crossed 95%: new alert
    assert notify.limit_alerts(limits.alerts(now=1001), enabled=False) == 0
    assert len(sent) == 2


def test_status_endpoint_lists_alerts():
    from siftctx import limits
    from tests.test_ux import _client

    limits.record("claude", _headers(0.9, 0.1))
    d = _client().get("/siftctx/api/status").json()
    assert d["alerts"][0]["level"] == "warn" and d["notify_limits"] is True


def test_a_rejected_window_is_a_limit_even_below_100_percent():
    from siftctx import limits

    limits.record("claude", _headers(0.7, 0.99, status="rejected", claim="seven_day"), now=1)
    got = {a["window"]: a["level"] for a in limits.alerts(now=1)}
    assert got == {"Weekly": "limit"}


def test_a_window_with_its_own_rejected_status_is_a_limit():
    from siftctx import limits

    headers = _headers(0.97, 0.1, status="rejected", claim="something_else")
    headers["anthropic-ratelimit-unified-5h-status"] = "rejected"
    limits.record("claude", headers, now=1)
    assert [(a["window"], a["level"]) for a in limits.alerts(now=1)] == [("5-hour", "limit")]


def test_alert_text_never_rounds_up_to_100_percent():
    from siftctx import limits

    limits.record("claude", _headers(0.996, 0.1), now=1)
    title, _ = limits.alert_text(limits.alerts(now=1)[0])
    assert "99% of the 5-hour limit used" in title
