"""Persistent, resumable cache of per-domain mail-exchanger lookups.

Ten million addresses collapse to a far smaller number of distinct domains
(typically a few hundred thousand), so the cache is what turns an
intractable amount of DNS traffic into a manageable one. It is also what
makes a run resumable: kill the process halfway through and every domain
already resolved is still there on restart.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

SCHEMA_VERSION = 1

# Per-status freshness. Negative and indeterminate results expire quickly:
# an unregistered domain may get registered, and an "unknown" is usually a
# resolver having a bad minute rather than a fact about the domain.
DEFAULT_TTL_DAYS = {
    "mx_ok": 30.0,
    "a_fallback": 30.0,
    "null_mx": 30.0,
    "no_mail": 7.0,
    "nxdomain": 7.0,
    "unknown": 0.5,
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS domains (
    domain     TEXT PRIMARY KEY,
    status     TEXT NOT NULL,
    mx_hosts   TEXT NOT NULL DEFAULT '',
    rcode      TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS domains_status ON domains(status);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass(slots=True)
class DomainRecord:
    domain: str
    status: str
    mx_hosts: str = ""
    rcode: str = ""
    checked_at: float = 0.0


class DomainCache:
    """SQLite-backed store of domain lookup results."""

    def __init__(self, path: str | Path, ttl_days: dict[str, float] | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl_days = dict(DEFAULT_TTL_DAYS)
        if ttl_days:
            self.ttl_days.update(ttl_days)

        self.conn = sqlite3.connect(str(self.path))
        # WAL plus a relaxed sync keeps a multi-hour resolve run from being
        # bottlenecked on fsync. A crash can cost the last few commits, which
        # only means re-resolving a handful of domains.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(_SCHEMA)
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def __enter__(self) -> "DomainCache":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- reads ------------------------------------------------------------

    def _is_fresh(self, status: str, checked_at: float, now: float) -> bool:
        ttl = self.ttl_days.get(status, 7.0) * 86400.0
        return (now - checked_at) < ttl

    def fresh_statuses(self) -> dict[str, str]:
        """Every unexpired entry as ``{domain: status}``.

        Loaded into memory in one pass because the join against the address
        stream needs random access and a per-row SQLite lookup across ten
        million rows would dominate the runtime.
        """
        now = time.time()
        result: dict[str, str] = {}
        for domain, status, checked_at in self.conn.execute(
            "SELECT domain, status, checked_at FROM domains"
        ):
            if self._is_fresh(status, checked_at, now):
                result[domain] = status
        return result

    def get(self, domain: str) -> DomainRecord | None:
        row = self.conn.execute(
            "SELECT domain, status, mx_hosts, rcode, checked_at FROM domains "
            "WHERE domain = ?",
            (domain,),
        ).fetchone()
        if row is None:
            return None
        record = DomainRecord(*row)
        if not self._is_fresh(record.status, record.checked_at, time.time()):
            return None
        return record

    def status_counts(self) -> Counter:
        counts: Counter = Counter()
        for status, count in self.conn.execute(
            "SELECT status, COUNT(*) FROM domains GROUP BY status"
        ):
            counts[status] = count
        return counts

    def iter_records(self) -> Iterator[DomainRecord]:
        for row in self.conn.execute(
            "SELECT domain, status, mx_hosts, rcode, checked_at FROM domains "
            "ORDER BY domain"
        ):
            yield DomainRecord(*row)

    def __len__(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM domains").fetchone()[0]

    # -- writes -----------------------------------------------------------

    def put_many(self, records: Iterable[DomainRecord]) -> int:
        now = time.time()
        rows = [
            (r.domain, r.status, r.mx_hosts, r.rcode, r.checked_at or now)
            for r in records
        ]
        if not rows:
            return 0
        self.conn.executemany(
            "INSERT INTO domains(domain, status, mx_hosts, rcode, checked_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(domain) DO UPDATE SET "
            "  status=excluded.status, mx_hosts=excluded.mx_hosts, "
            "  rcode=excluded.rcode, checked_at=excluded.checked_at",
            rows,
        )
        self.conn.commit()
        return len(rows)
