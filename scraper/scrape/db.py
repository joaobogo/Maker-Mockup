"""SQLite storage. Upsert by record key so re-runs update instead of duplicating."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import kind_of

DEFAULT_DB = Path(os.environ.get("SCRAPE_DB", "data/scrape.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    source     TEXT NOT NULL,
    query      TEXT,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    status     TEXT NOT NULL DEFAULT 'running',
    items      INTEGER NOT NULL DEFAULT 0,
    error      TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    run_id      INTEGER,
    source      TEXT,
    title       TEXT,
    company     TEXT,
    location    TEXT,
    remote      INTEGER,
    salary      TEXT,
    url         TEXT,
    posted_at   TEXT,
    tags        TEXT,
    description TEXT,
    external_id TEXT,
    first_seen  TEXT,
    last_seen   TEXT
);

CREATE TABLE IF NOT EXISTS places (
    id         TEXT PRIMARY KEY,
    run_id     INTEGER,
    source     TEXT,
    name       TEXT,
    category   TEXT,
    address    TEXT,
    phone      TEXT,
    website    TEXT,
    rating     REAL,
    reviews    INTEGER,
    lat        REAL,
    lng        REAL,
    hours      TEXT,
    url        TEXT,
    first_seen TEXT,
    last_seen  TEXT
);

CREATE TABLE IF NOT EXISTS pages (
    id         TEXT PRIMARY KEY,
    run_id     INTEGER,
    source     TEXT,
    url        TEXT,
    title      TEXT,
    emails     TEXT,
    phones     TEXT,
    socials    TEXT,
    data       TEXT,
    text       TEXT,
    first_seen TEXT,
    last_seen  TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_run   ON jobs(run_id);
CREATE INDEX IF NOT EXISTS idx_places_run ON places(run_id);
CREATE INDEX IF NOT EXISTS idx_pages_run  ON pages(run_id);
"""

TABLES = ("jobs", "places", "pages")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str = DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- runs -------------------------------------------------------------
    def start_run(self, kind: str, source: str, query: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (kind, source, query, started_at) VALUES (?,?,?,?)",
            (kind, source, query, now()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def end_run(self, run_id: int, items: int, status: str = "ok", error: str = "") -> None:
        self.conn.execute(
            "UPDATE runs SET ended_at=?, status=?, items=?, error=? WHERE id=?",
            (now(), status, items, error or None, run_id),
        )
        self.conn.commit()

    def recent_runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)))

    # -- records ----------------------------------------------------------
    def save(self, record, run_id: int | None = None) -> bool:
        """Upsert one record. Returns True if it was new."""
        table = kind_of(record)
        row = record.as_row()
        row["id"] = record.key()
        row["run_id"] = run_id
        ts = now()
        cols = list(row) + ["first_seen", "last_seen"]
        vals = list(row.values()) + [ts, ts]
        updates = ", ".join(f"{c}=excluded.{c}" for c in row if c != "id")
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}, last_seen=excluded.last_seen"
        )
        exists = self.conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (row["id"],)).fetchone()
        self.conn.execute(sql, vals)
        self.conn.commit()
        return exists is None

    def save_all(self, records: Iterable, run_id: int | None = None) -> tuple[int, int]:
        new = total = 0
        for r in records:
            total += 1
            if self.save(r, run_id):
                new += 1
        return new, total

    # -- reads ------------------------------------------------------------
    def select(
        self,
        table: str,
        *,
        run_id: int | None = None,
        source: str | None = None,
        since: str | None = None,
        contains: str | None = None,
        limit: int | None = None,
    ) -> list[sqlite3.Row]:
        if table not in TABLES:
            raise ValueError(f"unknown table {table!r} (pick one of {', '.join(TABLES)})")
        where, args = [], []
        if run_id is not None:
            where.append("run_id = ?")
            args.append(run_id)
        if source:
            where.append("source = ?")
            args.append(source)
        if since:
            where.append("last_seen >= ?")
            args.append(since)
        if contains:
            cols = [c[1] for c in self.conn.execute(f"PRAGMA table_info({table})")]
            text_cols = [c for c in cols if c not in ("run_id", "rating", "reviews", "lat", "lng")]
            where.append("(" + " OR ".join(f"IFNULL({c},'') LIKE ?" for c in text_cols) + ")")
            args += [f"%{contains}%"] * len(text_cols)
        sql = f"SELECT * FROM {table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY last_seen DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return list(self.conn.execute(sql, args))

    def counts(self) -> dict[str, int]:
        return {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}

    def close(self) -> None:
        self.conn.close()


def row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    if d.get("data"):
        try:
            d["data"] = json.loads(d["data"])
        except (TypeError, ValueError):
            pass
    return d
