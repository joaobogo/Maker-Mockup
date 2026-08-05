"""Delivery history and suppression.

Two jobs, both about not wasting leadership's attention:

* an account that was delivered recently is not delivered again until its
  recheck date, unless something material changed;
* accounts leadership has already judged (rejected, already known) are
  suppressed for a cooling-off period.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from taasflow_intent.feedback import Outcome
from taasflow_intent.models import ScoredAccount


#: How long a judgement suppresses an account, in days.
SUPPRESSION_DAYS: dict[Outcome, int] = {
    Outcome.REJECTED: 120,
    Outcome.WRONG_COMPANY: 365,
    Outcome.FALSE_HIRING_SIGNAL: 90,
    Outcome.ALREADY_KNOWN: 180,
    Outcome.WRONG_TIMING: 60,
    Outcome.WRONG_BUYER: 14,  # short: the account was right, the person was not
    Outcome.APPROVED: 30,
    Outcome.OPPORTUNITY_CREATED: 365,
    Outcome.CLOSED_CUSTOMER: 3650,
}


@dataclass
class DeliveryRecord:
    domain: str
    delivered_on: date
    recheck_on: date
    buyer_linkedin_url: str = ""
    intent: int = 0
    relevant_roles: int = 0
    segment: str = ""
    #: Intent factor points at delivery, so recalibration can learn which
    #: factors actually preceded meetings and opportunities.
    factor_points: dict[str, float] = field(default_factory=dict)
    #: Latest judgement, if leadership has given one.
    outcome: Outcome | None = None
    outcome_on: date | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["delivered_on"] = self.delivered_on.isoformat()
        data["recheck_on"] = self.recheck_on.isoformat()
        data["outcome"] = self.outcome.value if self.outcome else None
        data["outcome_on"] = self.outcome_on.isoformat() if self.outcome_on else None
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DeliveryRecord":
        return cls(
            domain=raw["domain"],
            delivered_on=date.fromisoformat(raw["delivered_on"]),
            recheck_on=date.fromisoformat(raw["recheck_on"]),
            buyer_linkedin_url=raw.get("buyer_linkedin_url", ""),
            intent=raw.get("intent", 0),
            relevant_roles=raw.get("relevant_roles", 0),
            segment=raw.get("segment", ""),
            factor_points=raw.get("factor_points") or {},
            outcome=Outcome(raw["outcome"]) if raw.get("outcome") else None,
            outcome_on=(
                date.fromisoformat(raw["outcome_on"]) if raw.get("outcome_on") else None
            ),
        )


@dataclass
class HistoryStore:
    path: Path | None = None
    records: dict[str, DeliveryRecord] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "HistoryStore":
        p = Path(path)
        store = cls(path=p)
        if p.exists():
            raw = json.loads(p.read_text())
            store.records = {
                domain: DeliveryRecord.from_dict(record)
                for domain, record in raw.items()
            }
        return store

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {d: r.to_dict() for d, r in self.records.items()}, indent=2, sort_keys=True
            )
        )

    # -- suppression -------------------------------------------------------

    def suppression_reason(
        self, scored: ScoredAccount, *, as_of: date
    ) -> str | None:
        """Why this account should not be delivered now, or ``None``."""
        record = self.records.get(scored.account.domain)
        if record is None:
            return None

        if record.outcome is not None and record.outcome_on is not None:
            window = SUPPRESSION_DAYS.get(record.outcome)
            if window is not None and as_of < record.outcome_on + timedelta(days=window):
                until = record.outcome_on + timedelta(days=window)
                # A different buyer at an account judged "wrong buyer" is the
                # point of that feedback, so let it through.
                if record.outcome is Outcome.WRONG_BUYER and _buyer_changed(
                    record, scored
                ):
                    return None
                return (
                    f"suppressed until {until.isoformat()} after "
                    f"'{record.outcome.value}'"
                )

        if as_of < record.recheck_on:
            # Material change re-opens the account before its recheck date.
            if _materially_changed(record, scored):
                return None
            return f"already delivered {record.delivered_on.isoformat()}, recheck {record.recheck_on.isoformat()}"
        return None

    def record_delivery(self, scored: ScoredAccount, *, as_of: date) -> None:
        self.records[scored.account.domain] = DeliveryRecord(
            domain=scored.account.domain,
            delivered_on=as_of,
            recheck_on=scored.recheck_on or as_of,
            buyer_linkedin_url=(
                scored.committee.primary.linkedin_url if scored.committee.primary else ""
            ),
            intent=scored.intent.total,
            relevant_roles=getattr(scored.hiring, "relevant_count", 0),
            segment=scored.account.segment,
            factor_points={f.key: f.points for f in scored.intent.factors},
        )

    def record_outcome(
        self, domain: str, outcome: Outcome, *, on: date
    ) -> DeliveryRecord | None:
        record = self.records.get(domain)
        if record is None:
            return None
        record.outcome = outcome
        record.outcome_on = on
        return record


def _buyer_changed(record: DeliveryRecord, scored: ScoredAccount) -> bool:
    primary = scored.committee.primary
    return bool(primary and primary.linkedin_url != record.buyer_linkedin_url)


def _materially_changed(record: DeliveryRecord, scored: ScoredAccount) -> bool:
    """A meaningfully stronger picture justifies an early second look."""
    roles_now = getattr(scored.hiring, "relevant_count", 0)
    return (
        scored.intent.total >= record.intent + 15
        or roles_now >= record.relevant_roles + 5
    )


def apply_suppression(
    delivered: list[ScoredAccount], store: HistoryStore, *, as_of: date
) -> tuple[list[ScoredAccount], list[tuple[ScoredAccount, str]]]:
    keep: list[ScoredAccount] = []
    suppressed: list[tuple[ScoredAccount, str]] = []
    for scored in delivered:
        reason = store.suppression_reason(scored, as_of=as_of)
        if reason:
            suppressed.append((scored, reason))
        else:
            keep.append(scored)
    return keep, suppressed
