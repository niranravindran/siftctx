"""Plan usage limits seen on the way back from the provider, per account.

Anthropic answers subscription (Claude Code login) requests with
`anthropic-ratelimit-unified-*` headers: how much of the 5-hour and weekly
limits is used, when they reset, and whether a limit has been hit. The proxy
passes these headers through untouched; this keeps the latest values per
account ("claude", "claude:work") so the dashboard can show them. Only these
numbers are kept (in ~/.siftctx/limits.json, so they survive a restart),
never auth headers, and nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import threading
import time

PREFIX = "anthropic-ratelimit-unified-"
WINDOWS = (("5h", "5-hour"), ("7d", "Weekly"))
_LENGTH = {"5h": 5 * 3600, "7d": 7 * 86400}  # seconds

_lock = threading.Lock()
_latest: dict[str, dict] | None = None
_saved_at: dict[str, float] = {}


def _path():
    from siftctx.store import home_dir

    return home_dir() / "limits.json"


def _load() -> dict[str, dict]:
    global _latest
    if _latest is None:
        try:
            data = json.loads(_path().read_text("utf-8"))
            _latest = {k: v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            _latest = {}
    return _latest


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse(headers) -> dict | None:
    """The limits in a response's headers, or None if it has none."""
    h = {k.lower(): v for k, v in headers.items() if k.lower().startswith(PREFIX)}
    if not h:
        return None
    windows = []
    for key, label in WINDOWS:
        used = _float(h.get(f"{PREFIX}{key}-utilization"))
        if used is None:
            continue
        windows.append(
            {
                "key": key,
                "label": label,
                "used": max(0.0, min(used, 1.0)),
                "reset": _float(h.get(f"{PREFIX}{key}-reset")),
                "status": h.get(f"{PREFIX}{key}-status", ""),
            }
        )
    return {
        "status": h.get(f"{PREFIX}status", ""),
        "claim": h.get(f"{PREFIX}representative-claim", ""),
        "windows": windows,
    }


def record(label: str, headers, now: float | None = None) -> None:
    found = parse(headers)
    if found is None:
        return
    found["seen"] = time.time() if now is None else now
    with _lock:
        data = _load()
        old = data.get(label)
        data[label] = found
        same = old is not None and _values(old) == _values(found)
        if not same or found["seen"] - _saved_at.get(label, 0) > 300:
            _save(data)
            _saved_at[label] = found["seen"]


def _values(item: dict) -> dict:
    return {k: v for k, v in item.items() if k != "seen"}


def _save(data: dict) -> None:
    """Write the file, keeping newer entries another proxy may have saved."""
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            on_disk = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            on_disk = {}
        for label, item in on_disk.items() if isinstance(on_disk, dict) else ():
            mine = data.get(label)
            if isinstance(item, dict) and (mine is None or item.get("seen", 0) > mine["seen"]):
                data[label] = item
        tmp = path.with_name(f"limits.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data), "utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # only a cache for the dashboard


def runs_out(window: dict, seen: float) -> float | None:
    """When a limit would be used up at the window's average pace so far, or None
    if that is after it resets, or too early in the window to say."""
    used, reset = float(window.get("used") or 0), window.get("reset")
    length = _LENGTH.get(window.get("key", ""))
    if not reset or not length or not 0.1 <= used < 1:
        return None
    elapsed = seen - (reset - length)
    if elapsed < length * 0.05:
        return None
    end = seen + (1 - used) * elapsed / used
    return end if end < reset else None


def latest(label: str, now: float | None = None) -> dict | None:
    """The last limits seen for an account; windows past their reset read as unused.

    A "limit reached" status is cleared only once the window that caused it
    (Anthropic names it in the representative-claim header) has reset.
    """
    now = time.time() if now is None else now
    with _lock:
        item = _load().get(label)
        if item is None:
            return None
        item = json.loads(json.dumps(item))
    expired = set()
    for w in item.get("windows", []):
        if w.get("reset") and w["reset"] <= now:
            w.update(used=0.0, status="allowed", reset=None, expired=True)
            expired.add(w["key"])
        else:
            end = runs_out(w, item.get("seen") or now)
            w["runs_out"] = end if end and end > now else None  # old figures can be overtaken
    claim = {"five_hour": "5h", "seven_day": "7d"}.get(item.get("claim", ""))
    if item.get("status") == "rejected" and claim and claim in expired:
        item["status"] = "allowed"
    return item


# ---------------------------------------------------------------- alerts

WARN_AT = 0.8
HIGH_AT = 0.95


def account_name(label: str) -> str:
    """'claude' -> 'Claude Code (normal login)', 'claude:work' -> 'Claude Code · work'."""
    agent, _, profile = label.partition(":")
    names = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}
    name = names.get(agent, agent)
    return f"{name} · {profile}" if profile else f"{name} (normal login)"


def alerts(now: float | None = None) -> list[dict]:
    """Accounts close to (80%, 95%) or at a plan usage limit, most urgent first.

    `key` names one alert (account, window, reset time and level), so a notifier
    can tell each one once instead of every time it polls.
    """
    now = time.time() if now is None else now
    with _lock:
        labels = sorted(_load())
    out = []
    for label in labels:
        item = latest(label, now)
        if not item:
            continue
        claim = {"five_hour": "5h", "seven_day": "7d"}.get(item.get("claim", ""))
        for w in item.get("windows", []):
            used = float(w.get("used") or 0)
            rejected = w.get("status") == "rejected" or (
                item.get("status") == "rejected" and claim == w.get("key")
            )
            if rejected or used >= 1:
                level = "limit"
            elif used >= HIGH_AT:
                level = "high"
            elif used >= WARN_AT:
                level = "warn"
            else:
                continue
            out.append(
                {
                    "label": label,
                    "account": account_name(label),
                    "window": w.get("label", w.get("key", "")),
                    "used": round(used, 3),
                    "reset": w.get("reset"),
                    "runs_out": w.get("runs_out"),
                    "level": level,
                    "key": f"{label}|{w.get('key')}|{int(w.get('reset') or 0)}|{level}",
                }
            )
    rank = {"limit": 0, "high": 1, "warn": 2}
    return sorted(out, key=lambda a: (rank[a["level"]], -a["used"], a["label"]))


def alert_text(a: dict) -> tuple[str, str]:
    """(title, body) for a notification."""
    pct = min(round(a["used"] * 100), 99)  # shown only below the limit; never round up to 100
    when = ""
    if a.get("reset"):
        when = " Resets " + time.strftime("%a %H:%M", time.localtime(a["reset"])) + "."
    if a["level"] == "limit":
        title = f"{a['account']}: {a['window']} limit reached"
        body = f"Switch to another account from the Siftctx dashboard.{when}"
    else:
        title = f"{a['account']}: {pct}% of the {a['window'].lower()} limit used"
        if a.get("runs_out"):
            at = time.strftime("%a %H:%M", time.localtime(a["runs_out"]))
            when = f" At this pace it runs out {at}.{when}"
        body = f"You can switch accounts from the Siftctx dashboard.{when}"
    return title, body
