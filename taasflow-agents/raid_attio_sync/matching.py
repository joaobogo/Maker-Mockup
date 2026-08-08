"""Pairing RAID rows to Attio tasks.

Three tiers, cheapest and most certain first:

  1. `AttioID` on the RAID row. Exact, free, and what every previous run leaves
     behind. Most of a steady-state night resolves here.
  2. RAID ref parsed out of the task content (`... | RAID: DEP-027`). Exact, but
     only trusted when the ref identifies exactly one row on each side — several
     live tasks share a ref (RSK-019 appears on two), and a shared ref is an
     ambiguity, not a pairing.
  3. Fuzzy: client + title similarity + due proximity. All three -> link.
     Two of three -> digest. Fewer -> not a pair.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .model import Item, client_segments, normalize_text


@dataclass
class Pair:
    raid: Item
    attio: Item
    tier: str
    score: float = 1.0
    reasons: list[str] = field(default_factory=list)
    newly_linked: bool = False


@dataclass
class Maybe:
    raid: Item
    attio: Item
    score: float
    criteria: dict[str, bool]
    reasons: list[str] = field(default_factory=list)
    overlap: float = 0.0

    @property
    def met(self) -> int:
        return sum(1 for v in self.criteria.values() if v)

    @property
    def affinity(self) -> float:
        """How related these two titles are at all, by the more generous measure."""
        return max(self.score, self.overlap)


@dataclass
class MatchResult:
    pairs: list[Pair] = field(default_factory=list)
    maybes: list[Maybe] = field(default_factory=list)
    raid_only: list[Item] = field(default_factory=list)
    attio_only: list[Item] = field(default_factory=list)
    ambiguous_refs: list[dict] = field(default_factory=list)
    stale_links: list[dict] = field(default_factory=list)


STOPWORDS = {
    "a", "an", "and", "at", "by", "for", "from", "in", "into", "of", "on", "or",
    "the", "to", "with", "why", "how", "is", "are", "be", "get", "new",
}


def title_similarity(a: str, b: str) -> float:
    """Order-sensitive similarity — the bar for linking without asking.

    Deliberately order-sensitive: a token-set score calls 'UAE campaign list'
    and 'UAE list - campaigns' identical, and that is precisely the pair that
    must reach a human instead of being auto-linked. Ordered, it scores 0.74 and
    falls short of the 0.82 threshold.
    """
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def title_overlap(a: str, b: str) -> float:
    """Order-insensitive token overlap — the bar for being worth *asking* about.

    Two titles for the same task can share their content words and share almost
    no ordering ('UAE list prep' / 'Prepare Flow UAE targeting list' scores 0.36
    ordered, 0.67 here). This measure only ever promotes a pair into the digest;
    it can never cause a link.
    """
    ta = {t for t in normalize_text(a).split() if t not in STOPWORDS}
    tb = {t for t in normalize_text(b).split() if t not in STOPWORDS}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def clients_match(a: str, b: str) -> bool:
    sa, sb = set(client_segments(a)), set(client_segments(b))
    if not sa or not sb:
        return False
    return bool(sa & sb)


def due_proximate(a: Item, b: Item, days: int) -> bool:
    if a.due is None and b.due is None:
        # Neither side has a deadline; they agree on that. Client + title still
        # have to carry the pairing on their own.
        return True
    if a.due is None or b.due is None:
        return False
    return abs((a.due - b.due).days) <= days


def score_candidate(raid: Item, attio: Item, cfg) -> Maybe:
    matching_cfg = cfg["matching"]
    sim = title_similarity(raid.title, attio.title)
    overlap = title_overlap(raid.title, attio.title)
    criteria = {
        "client": clients_match(raid.client, attio.client),
        "title": sim >= matching_cfg["title_similarity_threshold"],
        "due": due_proximate(raid, attio, matching_cfg["due_proximity_days"]),
    }
    reasons = [
        f"client {'match' if criteria['client'] else 'differs'} "
        f"({raid.client or '—'} / {attio.client or '—'})",
        f"title similarity {sim:.2f} "
        f"({'>=' if criteria['title'] else '<'} {matching_cfg['title_similarity_threshold']}), "
        f"word overlap {overlap:.2f}",
        f"due {'within' if criteria['due'] else 'outside'} "
        f"{matching_cfg['due_proximity_days']}d "
        f"({raid.due or '—'} / {attio.due or '—'})",
    ]
    return Maybe(
        raid=raid, attio=attio, score=sim, criteria=criteria, reasons=reasons, overlap=overlap
    )


def match(raid_items: list[Item], attio_items: list[Item], cfg) -> MatchResult:
    result = MatchResult()
    attio_by_id = {item.key: item for item in attio_items}
    used_raid: set[str] = set()
    used_attio: set[str] = set()
    stale_keys: set[str] = set()

    # --- tier 1: existing AttioID link -------------------------------------
    for raid in raid_items:
        if not raid.attio_id:
            continue
        attio = attio_by_id.get(raid.attio_id)
        if attio is None:
            # The link points at a task that is gone. Deletes never propagate:
            # flag it, do not clear the row and do not recreate the task.
            result.stale_links.append(
                {
                    "raid_ref": raid.ref,
                    "attio_id": raid.attio_id,
                    "title": raid.title,
                    "reason": "AttioID does not resolve to a live task",
                }
            )
            # It may still re-pair below if the task was recreated with a new id,
            # but it must never fall through to "unpaired -> create". Making a
            # replacement task for a deleted one is a delete propagating.
            stale_keys.add(raid.key)
            continue
        if attio.key in used_attio:
            continue
        result.pairs.append(Pair(raid=raid, attio=attio, tier="attio_id"))
        used_raid.add(raid.key)
        used_attio.add(attio.key)

    # --- tier 2: RAID ref carried in task content --------------------------
    raid_by_ref: dict[str, list[Item]] = defaultdict(list)
    for raid in raid_items:
        if raid.key in used_raid or not raid.raid_ref:
            continue
        raid_by_ref[raid.raid_ref.upper()].append(raid)

    attio_by_ref: dict[str, list[Item]] = defaultdict(list)
    for attio in attio_items:
        if attio.key in used_attio:
            continue
        for ref in attio.raid_refs:
            attio_by_ref[ref.upper()].append(attio)

    for ref, raid_candidates in raid_by_ref.items():
        attio_candidates = [a for a in attio_by_ref.get(ref, []) if a.key not in used_attio]
        if not attio_candidates:
            continue
        if len(raid_candidates) != 1 or len(attio_candidates) != 1:
            result.ambiguous_refs.append(
                {
                    "ref": ref,
                    "raid_rows": [r.ref for r in raid_candidates],
                    "attio_tasks": [a.ref for a in attio_candidates],
                    "reason": "RAID ref claimed by more than one row or task — not auto-linked",
                }
            )
            continue
        raid, attio = raid_candidates[0], attio_candidates[0]
        if raid.key in used_raid:
            continue
        result.pairs.append(
            Pair(
                raid=raid,
                attio=attio,
                tier="raid_ref",
                reasons=[f"task content carries RAID: {ref}"],
                newly_linked=True,
            )
        )
        used_raid.add(raid.key)
        used_attio.add(attio.key)

    # --- tier 3: fuzzy ------------------------------------------------------
    open_raid = [r for r in raid_items if r.key not in used_raid]
    open_attio = [a for a in attio_items if a.key not in used_attio]

    floor = cfg["matching"].get("digest_floor", 0.5)
    scored: list[Maybe] = []
    for raid in open_raid:
        for attio in open_attio:
            candidate = score_candidate(raid, attio, cfg)
            # Two of three criteria is the bar for asking, but only among titles
            # that are related at all. Same client + nearby dates alone describes
            # half the backlog, and that is how a digest runs away.
            if candidate.met >= 2 and candidate.affinity >= floor:
                scored.append(candidate)
    scored.sort(key=lambda m: (m.met, m.score, m.overlap), reverse=True)

    for candidate in scored:
        if candidate.raid.key in used_raid or candidate.attio.key in used_attio:
            continue
        if candidate.met == 3:
            result.pairs.append(
                Pair(
                    raid=candidate.raid,
                    attio=candidate.attio,
                    tier="fuzzy",
                    score=candidate.score,
                    reasons=candidate.reasons,
                    newly_linked=True,
                )
            )
            used_raid.add(candidate.raid.key)
            used_attio.add(candidate.attio.key)
        else:
            # Two of three. Never guessed — this is what the digest is for.
            result.maybes.append(candidate)

    claimed_by_maybe_raid = {m.raid.key for m in result.maybes}
    claimed_by_maybe_attio = {m.attio.key for m in result.maybes}

    result.raid_only = [
        r
        for r in raid_items
        if r.key not in used_raid
        and r.key not in claimed_by_maybe_raid
        and r.key not in stale_keys
    ]
    result.attio_only = [
        a for a in attio_items if a.key not in used_attio and a.key not in claimed_by_maybe_attio
    ]
    return result
