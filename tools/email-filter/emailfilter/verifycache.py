"""Durable work queue and result store for the SMTP verification stage.

Probing is slow and rate-limited by the receiving servers, so a real run
takes hours and will be interrupted -- by a laptop lid, a dropped VPN, a
deploy. The queue therefore lives on disk rather than in memory: every
address is enqueued once, every outcome is written as it is learned, and
restarting picks up exactly where it stopped.

Keeping the queue in SQLite also means the grouping by domain that the SMTP
stage depends on costs an index rather than a dictionary of several million
lists.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

STATUS_PENDING = "pending"

# Outcomes that will never change on a retry.
FINAL_STATUSES = frozenset(
    {"deliverable", "undeliverable", "accept_all", "skipped"}
)
# Outcomes worth another round: the server told us about itself, not the
# recipient.
RETRYABLE_STATUSES = frozenset({"temporary", "blocked", "unknown", STATUS_PENDING})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS probes (
    email      TEXT PRIMARY KEY,
    domain     TEXT NOT NULL,
    status     TEXT NOT NULL,
    code       INTEGER NOT NULL DEFAULT 0,
    text       TEXT NOT NULL DEFAULT '',
    attempts   INTEGER NOT NULL DEFAULT 0,
    checked_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS probes_domain ON probes(domain, status);
CREATE INDEX IF NOT EXISTS probes_status ON probes(status);

CREATE TABLE IF NOT EXISTS domain_policy (
    domain     TEXT PRIMARY KEY,
    catch_all  INTEGER NOT NULL DEFAULT 0,
    mx         TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL DEFAULT 0
);
"""


@dataclass(slots=True)
class ProbeRecord:
    email: str
    domain: str
    status: str
    code: int = 0
    text: str = ""
    attempts: int = 0
    checked_at: float = 0.0


class VerifyCache:
    def __init__(self, path: str | Path, ttl_days: float = 30.0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_days * 86400.0
        self.conn = sqlite3.connect(str(self.path))
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def __enter__(self) -> "VerifyCache":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- queue ------------------------------------------------------------

    def enqueue(self, pairs: Iterable[tuple[str, str]], batch: int = 20_000) -> int:
        """Add ``(email, domain)`` pairs as pending work.

        Addresses already carrying a final verdict are left untouched, so
        re-running against the same cache never re-probes a mailbox that has
        already given a definitive answer.
        """
        added = 0
        rows: list[tuple[str, str]] = []

        def flush(chunk: list[tuple[str, str]]) -> int:
            if not chunk:
                return 0
            cursor = self.conn.executemany(
                "INSERT INTO probes(email, domain, status) VALUES(?, ?, 'pending') "
                "ON CONFLICT(email) DO NOTHING",
                chunk,
            )
            return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

        for pair in pairs:
            rows.append(pair)
            if len(rows) >= batch:
                added += flush(rows)
                self.conn.commit()
                rows = []
        added += flush(rows)
        self.conn.commit()
        return added

    def pending_domains(self, max_attempts: int) -> list[tuple[str, int]]:
        """Domains with work left, most-loaded first.

        Ordering by volume means the long tail of single-address domains is
        not what the run is waiting on at the end.
        """
        placeholders = ",".join("?" for _ in RETRYABLE_STATUSES)
        return [
            (domain, count)
            for domain, count in self.conn.execute(
                f"SELECT domain, COUNT(*) FROM probes "
                f"WHERE status IN ({placeholders}) AND attempts < ? "
                f"GROUP BY domain ORDER BY COUNT(*) DESC",
                (*sorted(RETRYABLE_STATUSES), max_attempts),
            )
        ]

    def pending_for_domain(
        self, domain: str, max_attempts: int, limit: int = 0
    ) -> list[str]:
        placeholders = ",".join("?" for _ in RETRYABLE_STATUSES)
        query = (
            f"SELECT email FROM probes "
            f"WHERE domain = ? AND status IN ({placeholders}) AND attempts < ? "
            f"ORDER BY email"
        )
        params: list = [domain, *sorted(RETRYABLE_STATUSES), max_attempts]
        if limit:
            query += " LIMIT ?"
            params.append(limit)
        return [row[0] for row in self.conn.execute(query, params)]

    # -- results ----------------------------------------------------------

    def record_many(self, records: Iterable[ProbeRecord]) -> int:
        now = time.time()
        rows = [
            (r.status, r.code, r.text[:300], r.checked_at or now, r.email)
            for r in records
        ]
        if not rows:
            return 0
        self.conn.executemany(
            "UPDATE probes SET status = ?, code = ?, text = ?, "
            "attempts = attempts + 1, checked_at = ? WHERE email = ?",
            rows,
        )
        self.conn.commit()
        return len(rows)

    def get(self, email: str) -> ProbeRecord | None:
        row = self.conn.execute(
            "SELECT email, domain, status, code, text, attempts, checked_at "
            "FROM probes WHERE email = ?",
            (email,),
        ).fetchone()
        return ProbeRecord(*row) if row else None

    def statuses(self) -> dict[str, str]:
        return {
            email: status
            for email, status in self.conn.execute("SELECT email, status FROM probes")
        }

    def status_counts(self) -> Counter:
        counts: Counter = Counter()
        for status, count in self.conn.execute(
            "SELECT status, COUNT(*) FROM probes GROUP BY status"
        ):
            counts[status] = count
        return counts

    def iter_records(self) -> Iterator[ProbeRecord]:
        for row in self.conn.execute(
            "SELECT email, domain, status, code, text, attempts, checked_at "
            "FROM probes ORDER BY domain, email"
        ):
            yield ProbeRecord(*row)

    def __len__(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM probes").fetchone()[0]

    # -- per-domain policy ------------------------------------------------

    def set_policy(
        self, domain: str, *, catch_all: bool, mx: str = "", note: str = ""
    ) -> None:
        self.conn.execute(
            "INSERT INTO domain_policy(domain, catch_all, mx, note, checked_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(domain) DO UPDATE SET catch_all=excluded.catch_all, "
            "mx=excluded.mx, note=excluded.note, checked_at=excluded.checked_at",
            (domain, 1 if catch_all else 0, mx, note, time.time()),
        )
        self.conn.commit()

    def get_policy(self, domain: str) -> tuple[bool, str] | None:
        row = self.conn.execute(
            "SELECT catch_all, note, checked_at FROM domain_policy WHERE domain = ?",
            (domain,),
        ).fetchone()
        if row is None:
            return None
        catch_all, note, checked_at = row
        if time.time() - checked_at > self.ttl_seconds:
            return None
        return bool(catch_all), note

    def catch_all_domains(self) -> set[str]:
        return {
            row[0]
            for row in self.conn.execute(
                "SELECT domain FROM domain_policy WHERE catch_all = 1"
            )
        }
