"""Local store: original content (so compression is reversible) and savings history.

Originals are keyed by a hash of their content, so storing the same text twice
is a no-op and the same input always gets the same reference id.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path


def home_dir() -> Path:
    path = Path(os.environ.get("SLIMCTX_HOME", Path.home() / ".slimctx"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def ref_for(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS originals (
    ref TEXT PRIMARY KEY, content TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS request_log (
    ts REAL NOT NULL, agent TEXT, upstream TEXT, model TEXT,
    tokens_before INTEGER, tokens_after INTEGER, items INTEGER);
CREATE INDEX IF NOT EXISTS request_log_ts ON request_log (ts);
CREATE TABLE IF NOT EXISTS item_log (
    ts REAL NOT NULL, agent TEXT, tool TEXT, kind TEXT,
    tokens_before INTEGER, tokens_after INTEGER, ref TEXT);
CREATE INDEX IF NOT EXISTS item_log_ts ON item_log (ts);
"""


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else home_dir() / "store.db"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ------------------------------------------------------------ originals

    def put(self, content: str) -> str:
        ref = ref_for(content)
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO originals (ref, content, created) VALUES (?, ?, ?)",
                (ref, content, time.time()),
            )
            self._conn.commit()
        return ref

    def get(self, ref: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM originals WHERE ref = ?", (ref.strip(),)
            ).fetchone()
        return row[0] if row else None

    # ------------------------------------------------------------ history

    def record(self, agent: str, upstream: str, model: str, result) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO request_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    agent,
                    upstream,
                    model,
                    result.tokens_before,
                    result.tokens_after,
                    len(result.items),
                ),
            )
            self._conn.executemany(
                "INSERT INTO item_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (now, agent, i.tool or "", i.kind, i.tokens_before, i.tokens_after, i.ref)
                    for i in result.items
                ],
            )
            self._conn.commit()

    def stats(self, since: float = 0.0) -> dict:
        with self._lock:
            n, before, after = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0)"
                " FROM request_log WHERE ts >= ?",
                (since,),
            ).fetchone()
            compressed = self._conn.execute(
                "SELECT COUNT(*) FROM item_log WHERE ts >= ?", (since,)
            ).fetchone()[0]
            originals = self._conn.execute("SELECT COUNT(*) FROM originals").fetchone()[0]
        return {
            "requests": n,
            "tokens_before": before,
            "tokens_after": after,
            "tokens_saved": before - after,
            "percent_saved": round(100 * (before - after) / before, 1) if before else 0.0,
            "results_compressed": compressed,
            "originals_stored": originals,
        }

    def dashboard(self, since: float, bucket_seconds: int) -> dict:
        """Everything the dashboard shows, for requests at or after `since`."""
        q = self._conn.execute
        with self._lock:
            series = q(
                "SELECT CAST(ts / ? AS INTEGER) * ? AS b, COUNT(*),"
                " SUM(tokens_before), SUM(tokens_after)"
                " FROM request_log WHERE ts >= ? GROUP BY b ORDER BY b",
                (bucket_seconds, bucket_seconds, since),
            ).fetchall()
            by_agent = q(
                "SELECT COALESCE(NULLIF(agent,''),'other'), COUNT(*),"
                " SUM(tokens_before), SUM(tokens_after)"
                " FROM request_log WHERE ts >= ? GROUP BY 1",
                (since,),
            ).fetchall()
            by_kind = q(
                "SELECT kind, COUNT(*), SUM(tokens_before), SUM(tokens_after)"
                " FROM item_log WHERE ts >= ? GROUP BY kind",
                (since,),
            ).fetchall()
            by_tool = q(
                "SELECT COALESCE(NULLIF(tool,''),'(unknown)'), COUNT(*),"
                " SUM(tokens_before), SUM(tokens_after)"
                " FROM item_log WHERE ts >= ? GROUP BY 1"
                " ORDER BY SUM(tokens_before) - SUM(tokens_after) DESC LIMIT 10",
                (since,),
            ).fetchall()
            recent = q(
                "SELECT ts, agent, model, tokens_before, tokens_after, items"
                " FROM request_log WHERE ts >= ? ORDER BY ts DESC LIMIT 25",
                (since,),
            ).fetchall()

        def groups(rows):
            out = [
                {"name": r[0], "count": r[1], "before": r[2], "after": r[3], "saved": r[2] - r[3]}
                for r in rows
            ]
            return sorted(out, key=lambda g: (-g["saved"], g["name"]))

        return {
            "summary": self.stats(since),
            "bucket_seconds": bucket_seconds,
            "series": [
                {"t": r[0], "requests": r[1], "before": r[2], "after": r[3], "saved": r[2] - r[3]}
                for r in series
            ],
            "by_agent": groups(by_agent),
            "by_kind": groups(by_kind),
            "by_tool": groups(by_tool),
            "recent": [
                {
                    "ts": r[0],
                    "agent": r[1] or "other",
                    "model": r[2],
                    "before": r[3],
                    "after": r[4],
                    "items": r[5],
                }
                for r in recent
            ],
        }


_default: Store | None = None


def default_store() -> Store:
    global _default
    if _default is None:
        _default = Store()
    return _default
