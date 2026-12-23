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
CREATE TABLE IF NOT EXISTS retrieval_log (ts REAL NOT NULL, ref TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS retrieval_log_ts ON retrieval_log (ts);
CREATE TABLE IF NOT EXISTS left_log (
    ref TEXT NOT NULL, tool TEXT NOT NULL, ts REAL NOT NULL, agent TEXT, project TEXT,
    kind TEXT NOT NULL, tokens INTEGER NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY (ref, tool)) WITHOUT ROWID;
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
    # What filled the request, and the provider's own usage figures for it.
    ("request_log", "system_tokens", "INTEGER"),
    ("request_log", "tools_tokens", "INTEGER"),
    # Which agent conversation a session belongs to (a hash), and the note it was
    # given if it began with a compaction.
    ("sessions", "client", "TEXT"),
    ("sessions", "compacted", "TEXT"),
    ("sessions", "deleted", "INTEGER NOT NULL DEFAULT 0"),
    ("request_log", "input_tokens", "INTEGER"),
    ("request_log", "cache_read", "INTEGER"),
    ("request_log", "cache_write", "INTEGER"),
    ("request_log", "output_tokens", "INTEGER"),
]


# Results left alone that are written to left_log per request. Anything over it is
# written on the next turn (the history is sent again), so a first request with a
# long history doesn't wait for all of them.
LEFT_PER_REQUEST = 100
LEFT_REMEMBERED = 50_000  # keys kept in memory to skip results already logged
POOR_SHARE = 0.5  # `discover`: compressed, but more than half of it is still sent

# Agent name for the dashboard, with the profile when there is one: "claude:work".
_AGENT_LABEL = (
    "COALESCE(NULLIF(agent,''),'other')"
    " || CASE WHEN COALESCE(profile,'') != '' THEN ':' || profile ELSE '' END"
)


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else home_dir() / "store.db"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        # WAL: the dashboard, MCP server and CLI can read while the proxy writes.
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass  # e.g. a filesystem without shared memory; the default journal works
        self._conn.executescript(_SCHEMA)
        # An empty ref marks when tracking began: older outputs can't be judged.
        # Checked first, so opening the store doesn't take the write lock.
        if not self._conn.execute("SELECT 1 FROM retrieval_log LIMIT 1").fetchone():
            self._conn.execute("INSERT INTO retrieval_log VALUES (?, '')", (time.time(),))
        for table, column, kind in _MIGRATIONS:
            cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                except sqlite3.OperationalError as e:
                    # Another process opening the store just added it.
                    if "duplicate column" not in str(e):
                        raise
        self._conn.commit()
        # Statistics read on their own connection, so a dashboard refresh doesn't
        # hold up the proxy's writes (which happen while a request waits).
        self._rlock = threading.Lock()
        self._left_seen: set[tuple] = set()  # results left alone, already in left_log
        self._read = sqlite3.connect(self.path, check_same_thread=False, timeout=10)

    def execute(self, sql: str, params=()) -> list[tuple]:
        """Run one statement under the store's lock and commit; returns all rows."""
        with self._lock:
            try:
                rows = self._conn.execute(sql, params).fetchall()
                self._conn.commit()
            except sqlite3.Error:
                # An open transaction would keep later reads on an old snapshot.
                self._conn.rollback()
                raise
        return rows

    # ------------------------------------------------------------ retrievals

    def log_retrieval(self, ref: str) -> None:
        """Note that an agent asked for an original back. Never fails the request,
        and gives up quickly when the store is busy: it's only a statistic."""
        with self._lock:
            try:
                self._conn.execute("PRAGMA busy_timeout = 200")
                self._conn.execute("INSERT INTO retrieval_log VALUES (?, ?)", (time.time(), ref))
                self._conn.commit()
            except sqlite3.Error:
                self._conn.rollback()
            finally:
                self._conn.execute("PRAGMA busy_timeout = 10000")

    def retrievals(self, since: float = 0.0) -> list[dict]:
        """Per tool: outputs compressed, and how many of those were fetched back.

        A high share means compression is hiding something the agent needs.
        Counts start when this tracking was first installed.
        """
        with self._rlock:
            began = self._read.execute("SELECT MIN(ts) FROM retrieval_log").fetchone()[0]
            since = max(since, began or 0.0)
            rows = self._read.execute(
                "SELECT name, COUNT(*), SUM(ref IN"
                " (SELECT ref FROM retrieval_log WHERE ts >= ?)) FROM"
                " (SELECT DISTINCT COALESCE(NULLIF(tool,''),'(unknown)') AS name, ref"
                "  FROM item_log WHERE ts >= ? AND ref IS NOT NULL)"
                " GROUP BY name ORDER BY 3 DESC, 2 DESC, 1",
                (since, since),
            ).fetchall()
        return [
            {"name": n, "outputs": c, "fetched": f, "percent": round(100 * f / c, 1)}
            for n, c, f in rows
        ]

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
        system_tokens: int | None = None,
        tools_tokens: int | None = None,
    ) -> int:
        """Log a request; returns its row id (for `set_usage` once the reply is in)."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO request_log (ts, agent, upstream, model, tokens_before,"
                " tokens_after, items, latency_ms, project, usd_saved, profile,"
                " system_tokens, tools_tokens)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    system_tokens,
                    tools_tokens,
                ),
            )
            row = cur.lastrowid
            self._conn.executemany(
                "INSERT INTO item_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (now, agent, i.tool or "", i.kind, i.tokens_before, i.tokens_after, i.ref)
                    for i in result.items
                ],
            )
            left = self._new_left(getattr(result, "left", ()))
            if left:
                # The first sighting keeps its time; a new reason replaces the old.
                self._conn.executemany(
                    "INSERT INTO left_log (ref, tool, kind, tokens, reason, ts, agent, project)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (ref, tool) DO UPDATE SET"
                    " reason = excluded.reason, kind = excluded.kind"
                    " WHERE reason != excluded.reason",
                    [(*row, now, agent, project) for row in left.values() if row],
                )
            self._conn.commit()
            self._left_seen.update(left)
        return row

    def _new_left(self, left) -> dict[tuple, tuple | None]:
        """Log rows for results left alone that aren't logged yet, at most
        LEFT_PER_REQUEST. None for text that can't be hashed (lone surrogates)."""
        if len(self._left_seen) > LEFT_REMEMBERED:
            self._left_seen.clear()  # logged again at worst, which changes nothing
        new: dict[tuple, tuple | None] = {}
        for item in left:
            key = item.key()
            if key not in self._left_seen and key not in new:
                try:
                    new[key] = item.row()
                except UnicodeEncodeError:
                    new[key] = None
                if len(new) >= LEFT_PER_REQUEST:
                    break
        return new

    def discover(self, since: float = 0.0, project: str | None = None) -> dict:
        """Where tokens still go: results left alone, or compressed poorly, by tool and reason.

        Every distinct output counts once however often it was resent, at the size
        it was sent. `setting` is the config key that would help, or None.
        """
        from siftctx.discover import advice  # imports the pipeline, which imports this module

        where, args = "", ()
        if project:
            where, args = " AND project = ?", (project,)
        with self._rlock:
            began = self._read.execute("SELECT MIN(ts) FROM left_log").fetchone()[0]
            # A result that was compressed later (once old enough) isn't left alone. A
            # repeated read is: its first copy is still sent in full.
            rows = self._read.execute(
                "SELECT tool, reason, kind, COUNT(*), SUM(tokens), MAX(tokens) FROM left_log"
                f" WHERE ts >= ?{where} AND (ref, tool) NOT IN"
                " (SELECT ref, COALESCE(tool,'') FROM item_log"
                "  WHERE ref IS NOT NULL AND kind != 'repeat_read')"
                " GROUP BY 1, 2, 3",
                (since, *args),
            ).fetchall()
            if not project:  # item_log has no project
                rows += self._read.execute(
                    "SELECT tool, 'compressed_little', kind, COUNT(*), SUM(after), MAX(after) FROM"
                    # SQLite takes the other columns from the row with the latest ts.
                    " (SELECT COALESCE(tool,'') AS tool, kind, tokens_before AS before,"
                    "  tokens_after AS after, MAX(ts) FROM item_log"
                    "  WHERE ts >= ? AND ref IS NOT NULL AND kind != 'repeat_read'"
                    "  GROUP BY ref, tool)"
                    " WHERE after > before * ? GROUP BY 1, 2, 3",
                    (since, POOR_SHARE),
                ).fetchall()
        total = sum(r[4] for r in rows)
        found = [
            {
                "tool": tool or "(unknown)",
                "reason": reason,
                "kind": kind,
                "outputs": count,
                "tokens": tokens,
                "largest": largest,
                "percent": round(100 * tokens / total, 1) if total else 0.0,
                **advice(tool, reason, kind),
            }
            for tool, reason, kind, count, tokens, largest in rows
        ]
        found.sort(key=lambda r: (-r["tokens"], r["tool"], r["reason"], r["kind"]))
        return {"since": since, "tracking_since": began, "tokens": total, "rows": found}

    def set_usage(self, row: int, usage: dict) -> None:
        """The provider's token counts for a logged request (input, cache, output)."""
        cols = ("input_tokens", "cache_read", "cache_write", "output_tokens")
        values = [usage.get(c) for c in cols]
        if row is None or all(v is None for v in values):
            return
        with self._lock:
            self._conn.execute(
                "UPDATE request_log SET input_tokens = ?, cache_read = ?, cache_write = ?,"
                " output_tokens = ? WHERE rowid = ?",
                (*values, row),
            )
            self._conn.commit()

    def context(self, since: float = 0.0) -> dict:
        """What filled requests on average, and how much the prompt cache served."""
        with self._rlock:
            r = self._read.execute(
                "SELECT COUNT(*), AVG(system_tokens), AVG(tools_tokens),"
                " AVG(tokens_after), AVG(tokens_before - tokens_after)"
                " FROM request_log WHERE ts >= ? AND system_tokens IS NOT NULL",
                (since,),
            ).fetchone()
            u = self._read.execute(
                "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_read),0),"
                " COALESCE(SUM(cache_write),0), COALESCE(SUM(output_tokens),0)"
                " FROM request_log WHERE ts >= ? AND input_tokens IS NOT NULL",
                (since,),
            ).fetchone()
        n, system, tools, conv, saved = r
        un, inp, read, write, out = u
        total_in = inp + read + write
        return {
            "requests": n,
            "avg": {
                "system": round(system or 0),
                "tools": round(tools or 0),
                "conversation": round(conv or 0),
                "saved": round(saved or 0),
            },
            "usage_requests": un,
            "input_tokens": inp,
            "cache_read": read,
            "cache_write": write,
            "output_tokens": out,
            "cache_hit_percent": round(100 * read / total_in, 1) if total_in else None,
        }

    def current_session(self, gap: float = 1800.0, now: float | None = None) -> dict:
        """Savings since the last break of `gap` seconds without requests."""
        now = time.time() if now is None else now
        with self._rlock:
            rows = self._read.execute(
                "SELECT ts, tokens_before - tokens_after FROM request_log"
                " WHERE ts >= ? ORDER BY ts DESC",
                (now - 86400,),
            ).fetchall()
        if not rows or now - rows[0][0] > gap:
            return {"since": None, "requests": 0, "tokens_saved": 0}
        start, saved, count = rows[0][0], 0, 0
        prev = rows[0][0]
        for ts, s in rows:
            if prev - ts > gap:
                break
            start, saved, count, prev = ts, saved + (s or 0), count + 1, ts
        return {"since": start, "requests": count, "tokens_saved": saved}

    def stats(self, since: float = 0.0, project: str | None = None) -> dict:
        where, params = "ts >= ?", [since]
        if project:
            where += " AND project = ?"
            params.append(project)
        with self._rlock:
            n, before, after, usd = self._read.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0),"
                f" COALESCE(SUM(usd_saved),0) FROM request_log WHERE {where}",
                params,
            ).fetchone()
            unpriced = self._read.execute(
                "SELECT COALESCE(NULLIF(model,''),'(unknown)'), SUM(tokens_before - tokens_after)"
                f" FROM request_log WHERE {where} AND usd_saved IS NULL"
                " AND tokens_before > tokens_after GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
                params,
            ).fetchall()
            compressed, tool_before, tool_after = self._read.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0)"
                " FROM item_log WHERE ts >= ?",
                (since,),
            ).fetchone()
            originals = self._read.execute("SELECT COUNT(*) FROM originals").fetchone()[0]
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
        with self._rlock:
            return self._read.execute(
                "SELECT COALESCE(model,''), SUM(tokens_before - tokens_after) FROM request_log"
                " WHERE ts >= ? AND tokens_before > tokens_after GROUP BY 1",
                (since,),
            ).fetchall()

    def money_totals(self, since: float = 0.0) -> tuple[float, int]:
        """(USD saved, tokens saved) since a time: a light query for frequent refreshes."""
        with self._rlock:
            usd, saved = self._read.execute(
                "SELECT COALESCE(SUM(usd_saved),0), COALESCE(SUM(tokens_before - tokens_after),0)"
                " FROM request_log WHERE ts >= ?",
                (since,),
            ).fetchone()
        return usd, saved

    def usage_by_account(self) -> dict[str, dict]:
        """Per agent and account ("claude", "claude:work"): requests, savings, last use."""
        with self._rlock:
            rows = self._read.execute(
                f"SELECT {_AGENT_LABEL}, COUNT(*), SUM(tokens_before - tokens_after),"
                " COALESCE(SUM(usd_saved), 0), MAX(ts) FROM request_log GROUP BY 1"
            ).fetchall()
        return {
            r[0]: {"requests": r[1], "tokens_saved": r[2] or 0, "usd": r[3], "last_used": r[4]}
            for r in rows
        }

    def first_request_ts(self) -> float | None:
        with self._rlock:
            return self._read.execute("SELECT MIN(ts) FROM request_log").fetchone()[0]

    def request_items(self, ts: float, agent: str) -> list[dict]:
        """The results compressed in one request, biggest saving first.

        `ts` is the request's exact time, as `dashboard` returns it.
        """
        with self._rlock:
            rows = self._read.execute(
                "SELECT tool, kind, tokens_before, tokens_after, ref FROM item_log"
                " WHERE ts = ? AND agent = ? ORDER BY tokens_before - tokens_after DESC, rowid",
                (ts, agent),
            ).fetchall()
        return [
            {"tool": t or "(unknown)", "kind": k, "before": b, "after": a, "ref": r}
            for t, k, b, a, r in rows
        ]

    def project_totals(self, project: str) -> dict:
        """All-time totals for one project (requests that named it)."""
        with self._rlock:
            n, before, after = self._read.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), COALESCE(SUM(tokens_after),0)"
                " FROM request_log WHERE project = ?",
                (project,),
            ).fetchone()
        return {
            "requests": n,
            "tokens_before": before,
            "tokens_saved": before - after,
            "percent_saved": round(100 * (before - after) / before, 1) if before else 0.0,
        }

    def perf(self, since: float = 0.0) -> dict:
        """Compression latency (time Siftctx adds before forwarding a request)."""
        with self._rlock:
            rows = [
                r[0]
                for r in self._read.execute(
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
        q = self._read.execute
        with self._rlock:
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
                f"SELECT ts, {_AGENT_LABEL}, model, tokens_before, tokens_after, items,"
                " usd_saved, agent"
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
            "retrievals": self.retrievals(since),
            "recent": [
                {
                    "ts": r[0],
                    "agent": r[1] or "other",
                    "model": r[2],
                    "before": r[3],
                    "after": r[4],
                    "items": r[5],
                    "usd": r[6],
                    "log_agent": r[7],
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
