"""The digest: everything the run refused to decide on its own."""

from __future__ import annotations

import json
from pathlib import Path

from .matching import Maybe
from .model import Item


def pair_id(raid: Item, attio: Item) -> str:
    return f"{raid.ref}~{attio.key}"


def _fmt_item(item: Item) -> str:
    due = item.due.isoformat() if item.due else "no due date"
    return f"'{item.title or '(untitled)'}' ({item.client or 'no client'}, {due})"


def build_digest(result, cfg) -> tuple[str, list[dict]]:
    """Return (markdown, pending-pairs) for the run."""
    lines: list[str] = []
    pending: list[dict] = []

    lines.append(f"# RAID ⇄ Attio sync — digest for run {result.run_id}")
    lines.append("")
    lines.append(result.headline())
    lines.append("")

    if result.maybes:
        lines.append(f"## Confirm these pairs ({len(result.maybes)})")
        lines.append("")
        lines.append(
            "Each met two of the three tests (client, title similarity, due within "
            f"{cfg['matching']['due_proximity_days']} days) — not enough to link on its own."
        )
        lines.append("")
        for index, maybe in enumerate(result.maybes, start=1):
            ident = pair_id(maybe.raid, maybe.attio)
            lines.append(f"{index}. RAID {maybe.raid.ref} {_fmt_item(maybe.raid)}")
            lines.append(f"   ↔ Attio {maybe.attio.ref} {_fmt_item(maybe.attio)}")
            for reason in maybe.reasons:
                lines.append(f"   - {reason}")
            lines.append(f"   - confirm: `./scripts/run.sh decide {ident} yes|no`")
            lines.append("")
            pending.append(
                {
                    "id": ident,
                    "raid_ref": maybe.raid.ref,
                    "raid_title": maybe.raid.title,
                    "attio_id": maybe.attio.key,
                    "attio_title": maybe.attio.title,
                    "score": round(maybe.score, 3),
                    "criteria": maybe.criteria,
                }
            )

    if result.blocked:
        lines.append(f"## Changes the API would not take ({len(result.blocked)})")
        lines.append("")
        lines.append(
            "The conflict table says RAID wins these fields, but they live in Attio task "
            "content, which `PATCH /v2/tasks` does not accept. Apply by hand in Attio, or "
            "change the rule in config — not in the run."
        )
        lines.append("")
        for change in result.blocked:
            lines.append(f"- {change.describe()}")
        lines.append("")

    if result.flags:
        lines.append(f"## Flags ({len(result.flags)})")
        lines.append("")
        lines.append("Nothing here was acted on. Deletes never propagate in either direction.")
        lines.append("")
        for flag in result.flags:
            detail = ", ".join(f"{k}={v}" for k, v in flag.items() if k != "reason")
            lines.append(f"- **{flag.get('reason', 'flag')}** — {detail}")
        lines.append("")

    if not (result.maybes or result.blocked or result.flags):
        lines.append("Nothing needs your eyes. ✅")
        lines.append("")

    return "\n".join(lines), pending


def write_digest(result, cfg) -> tuple[Path, Path]:
    markdown, pending = build_digest(result, cfg)
    state = cfg.state_dir
    digest_path = state / f"digest-{result.run_id}.md"
    digest_path.write_text(markdown)

    pending_path = state / "pending-pairs.json"
    pending_path.write_text(json.dumps(pending, indent=2))

    latest = state / "digest-latest.md"
    latest.write_text(markdown)
    return digest_path, pending_path


def load_decisions(cfg) -> dict[str, str]:
    path = cfg.state_dir / "decisions.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text()) or {}
    except json.JSONDecodeError:
        return {}


def save_decision(cfg, ident: str, verdict: str) -> Path:
    path = cfg.state_dir / "decisions.json"
    decisions = load_decisions(cfg)
    decisions[ident] = verdict
    path.write_text(json.dumps(decisions, indent=2))
    return path


def apply_decisions(match_result, decisions: dict[str, str]) -> list[dict]:
    """Commit last night's answers: 'yes' links the pair, 'no' splits it apart."""
    from .matching import Pair

    if not decisions:
        return []

    applied: list[dict] = []
    remaining: list[Maybe] = []
    used_raid = {p.raid.key for p in match_result.pairs}
    used_attio = {p.attio.key for p in match_result.pairs}

    for maybe in match_result.maybes:
        ident = pair_id(maybe.raid, maybe.attio)
        verdict = (decisions.get(ident) or "").strip().lower()

        if verdict in ("yes", "y", "true", "link"):
            if maybe.raid.key in used_raid or maybe.attio.key in used_attio:
                continue
            match_result.pairs.append(
                Pair(
                    raid=maybe.raid,
                    attio=maybe.attio,
                    tier="approved",
                    score=maybe.score,
                    reasons=["confirmed by operator in a previous digest"],
                    newly_linked=True,
                )
            )
            used_raid.add(maybe.raid.key)
            used_attio.add(maybe.attio.key)
            applied.append({"id": ident, "verdict": "yes"})
        elif verdict in ("no", "n", "false", "split"):
            # Explicitly not the same task: let each side stand on its own.
            if maybe.raid.key not in used_raid:
                match_result.raid_only.append(maybe.raid)
                used_raid.add(maybe.raid.key)
            if maybe.attio.key not in used_attio:
                match_result.attio_only.append(maybe.attio)
                used_attio.add(maybe.attio.key)
            applied.append({"id": ident, "verdict": "no"})
        else:
            remaining.append(maybe)

    # An item claimed by a decision is no longer an open question.
    remaining = [
        m for m in remaining if m.raid.key not in used_raid and m.attio.key not in used_attio
    ]

    # ...and an item still under question must not also be created or imported.
    still_raid = {m.raid.key for m in remaining}
    still_attio = {m.attio.key for m in remaining}
    match_result.raid_only = _dedupe(
        [r for r in match_result.raid_only if r.key not in still_raid]
    )
    match_result.attio_only = _dedupe(
        [a for a in match_result.attio_only if a.key not in still_attio]
    )

    match_result.maybes = remaining
    return applied


def _dedupe(items: list[Item]) -> list[Item]:
    seen: set[str] = set()
    out: list[Item] = []
    for item in items:
        if item.key in seen:
            continue
        seen.add(item.key)
        out.append(item)
    return out
