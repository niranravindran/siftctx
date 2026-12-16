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

OLD_HOME_NAME = ".slim" + "ctx"  # the project's previous name


def home_dir() -> Path:
    custom = os.environ.get("SIFTCTX_HOME")
    path = Path(custom) if custom else Path.home() / ".siftctx"
    if not custom and not path.exists():
        old = Path.home() / OLD_HOME_NAME
        if old.is_dir():  # keep history, memories and settings from before the rename
            try:
                old.rename(path)
            except OSError:
                pass
    path.mkdir(parents=True, exist_ok=True)
    return path


def fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: any of the words, each quoted."""
    import re

    words = [w for w in re.findall(r"[\w-]+", text.lower()) if len(w) > 1]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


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
CREATE VIRTUAL TABLE IF NOT EXISTS originals_fts USING fts5(ref UNINDEXED, content);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL,
    project TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'note',
    agent TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, norm TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS memories_norm ON memories (project, norm);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
    project TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL, norm TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'new');
CREATE UNIQUE INDEX IF NOT EXISTS corrections_norm ON corrections (project, norm);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, project TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',
    started REAL NOT NULL, updated REAL NOT NULL, title TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL, useful INTEGER NOT NULL DEFAULT 0, context TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS sessions_updated ON sessions (project, updated);
CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(id UNINDEXED, text);
"""

# Columns added after 0.1.0; added in place to older databases.
_MIGRATIONS = [
    ("request_log", "latency_ms", "REAL"),
    ("request_log", "project", "TEXT"),
    ("request_log", "usd_saved", "REAL"),
    ("request_log", "profile", "TEXT"),
]


# Agent name for the dashboard, with the profile when there is one: "claude:work".
_AGENT_LABEL = (
    "COALESCE(NULLIF(agent,''),'other')"
    " || CASE WHEN COALESCE(profile,'') != '' THEN ':' || profile ELSE '' END"
)


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else home_dir() / "store.db"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        for table, column, kind in _MIGRATIONS:
            cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._conn.commit()

    def execute(self, sql: str, params=()) -> list[tuple]:
        """Run one statement under the store's lock and commit; returns all rows."""
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            self._conn.commit()
        return rows

    # ------------------------------------------------------------ originals

    def put(self, content: str) -> str:
        ref = ref_for(content)
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO originals (ref, content, created) VALUES (?, ?, ?)",
                (ref, content, time.time()),
            )
            if cur.rowcount:
                self._conn.execute(
                    "INSERT INTO originals_fts (ref, content) VALUES (?, ?)", (ref, content)
                )
            self._conn.commit()
        return ref

    def search_originals(self, query: str, limit: int = 5) -> list[dict]:
        """Full-text search across every stored original."""
        match = fts_query(query)
        if not match:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT ref, snippet(originals_fts, 1, '>>', '<<', ' … ', 24)"
                " FROM originals_fts WHERE originals_fts MATCH ? ORDER BY bm25(originals_fts)"
                " LIMIT ?",
                (match, limit),
            ).fetchall()
        return [{"ref": r[0], "snippet": r[1]} for r in rows]

    def get(self, ref: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM originals WHERE ref = ?", (ref.strip(),)
            ).fetchone()
        return row[0] if row else None

    # ------------------------------------------------------------ history

    def record(
        self,
        agent: str,
        upstream: str,
        model: str,
        result,
        latency_ms: float | None = None,
        project: str = "",
        usd_saved: float | None = None,
        profile: str = "",
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO request_log (ts, agent, upstream, model, tokens_before,"
                " tokens_after, items, latency_ms, project, usd_saved, profile)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    agent,
                    upstream,
                    model,
                    result.tokens_before,
                    result.tokens_after,
                    len(result.items),
                    latency_ms,
                    project,
                    usd_saved,
                    profile,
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

    def stats(self, since: float = 0.0, project: str | None = None) -> dict:
        where, params = "ts >= ?", [since]
        if project:
            where += " AND project = ?"
            params.append(project)
        with self._lock:
            n, before, after, usd = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0),"
                f" COALESCE(SUM(usd_saved),0) FROM request_log WHERE {where}",
                params,
            ).fetchone()
            unpriced = self._conn.execute(
                "SELECT COALESCE(NULLIF(model,''),'(unknown)'), SUM(tokens_before - tokens_after)"
                f" FROM request_log WHERE {where} AND usd_saved IS NULL"
                " AND tokens_before > tokens_after GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
                params,
            ).fetchall()
            compressed, tool_before, tool_after = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0)"
                " FROM item_log WHERE ts >= ?",
                (since,),
            ).fetchone()
            originals = self._conn.execute("SELECT COUNT(*) FROM originals").fetchone()[0]
        return {
            "requests": n,
            "tokens_before": before,
            "tokens_after": after,
            "tokens_saved": before - after,
            "percent_saved": round(100 * (before - after) / before, 1) if before else 0.0,
            "usd_saved": round(usd, 4),
            "unpriced_models": [{"model": m, "tokens_saved": t} for m, t in unpriced],
            "results_compressed": compressed,
            # Only the tool results Siftctx compressed (each turn they were sent).
            "tool_tokens_before": tool_before,
            "tool_tokens_after": tool_after,
            "tool_percent_saved": (
                round(100 * (tool_before - tool_after) / tool_before, 1) if tool_before else 0.0
            ),
            "originals_stored": originals,
        }

    def saved_by_model(self, since: float = 0.0) -> list[tuple[str, int]]:
        """Tokens removed per model, for pricing at list rates."""
        with self._lock:
            return self._conn.execute(
                "SELECT COALESCE(model,''), SUM(tokens_before - tokens_after) FROM request_log"
                " WHERE ts >= ? AND tokens_before > tokens_after GROUP BY 1",
                (since,),
            ).fetchall()

    def money_totals(self, since: float = 0.0) -> tuple[float, int]:
        """(USD saved, tokens saved) since a time: a light query for frequent refreshes."""
        with self._lock:
            usd, saved = self._conn.execute(
                "SELECT COALESCE(SUM(usd_saved),0), COALESCE(SUM(tokens_before - tokens_after),0)"
                " FROM request_log WHERE ts >= ?",
                (since,),
            ).fetchone()
        return usd, saved

    def usage_by_account(self) -> dict[str, dict]:
        """Per agent and account ("claude", "claude:work"): requests, savings, last use."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_AGENT_LABEL}, COUNT(*), SUM(tokens_before - tokens_after),"
                " COALESCE(SUM(usd_saved), 0), MAX(ts) FROM request_log GROUP BY 1"
            ).fetchall()
        return {
            r[0]: {"requests": r[1], "tokens_saved": r[2] or 0, "usd": r[3], "last_used": r[4]}
            for r in rows
        }

    def first_request_ts(self) -> float | None:
        with self._lock:
            return self._conn.execute("SELECT MIN(ts) FROM request_log").fetchone()[0]

    def perf(self, since: float = 0.0) -> dict:
        """Compression latency (time Siftctx adds before forwarding a request)."""
        with self._lock:
            rows = [
                r[0]
                for r in self._conn.execute(
                    "SELECT latency_ms FROM request_log WHERE ts >= ? AND latency_ms IS NOT NULL"
                    " ORDER BY latency_ms",
                    (since,),
                )
            ]
        if not rows:
            return {"requests": 0}

        def pct(p: float) -> float:
            return round(rows[min(len(rows) - 1, int(p * len(rows)))], 2)

        return {
            "requests": len(rows),
            "p50_ms": pct(0.5),
            "p90_ms": pct(0.9),
            "p99_ms": pct(0.99),
            "max_ms": round(rows[-1], 2),
            "mean_ms": round(sum(rows) / len(rows), 2),
        }

    def dashboard(self, since: float, bucket_seconds: int) -> dict:
        """Everything the dashboard shows, for requests at or after `since`."""
        q = self._conn.execute
        with self._lock:
            series = q(
                "SELECT CAST(ts / ? AS INTEGER) * ? AS b, COUNT(*),"
                " SUM(tokens_before), SUM(tokens_after), COALESCE(SUM(usd_saved),0)"
                " FROM request_log WHERE ts >= ? GROUP BY b ORDER BY b",
                (bucket_seconds, bucket_seconds, since),
            ).fetchall()
            by_agent = q(
                f"SELECT {_AGENT_LABEL}, COUNT(*),"
                " SUM(tokens_before), SUM(tokens_after), SUM(usd_saved)"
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
                f"SELECT ts, {_AGENT_LABEL}, model, tokens_before, tokens_after, items, usd_saved"
                " FROM request_log WHERE ts >= ? ORDER BY ts DESC LIMIT 25",
                (since,),
            ).fetchall()

        def groups(rows):
            out = [
                {"name": r[0], "count": r[1], "before": r[2], "after": r[3], "saved": r[2] - r[3]}
                | ({"usd": r[4]} if len(r) > 4 else {})
                for r in rows
            ]
            return sorted(out, key=lambda g: (-g["saved"], g["name"]))

        return {
            "summary": self.stats(since),
            "perf": self.perf(since),
            "bucket_seconds": bucket_seconds,
            "series": [
                {
                    "t": r[0],
                    "requests": r[1],
                    "before": r[2],
                    "after": r[3],
                    "saved": r[2] - r[3],
                    "usd": r[4],
                }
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
                    "usd": r[6],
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
