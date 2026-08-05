"""Adaptive Cards for the TaaSFlow Buyer Intent Queue.

The layout follows the card in section 11 of the brief: the account headline
first, then the three scores side by side, then *why now*, the likely problem,
the angle, the evidence links, the recommended action, and the feedback
controls that feed section 12's learning loop.

Cards are posted through the Teams Workflows app (Power Automate "When a Teams
webhook request is received"), which expects the standard message attachment
envelope produced by :func:`build_message`.
"""

from __future__ import annotations

from typing import Any

from taasflow_intent.evidence import LeadDossier


ADAPTIVE_CARD_VERSION = "1.5"
CARD_CONTENT_TYPE = "application/vnd.microsoft.card.adaptive"

#: The feedback controls.  Values are the vocabulary of
#: :class:`taasflow_intent.feedback.Outcome`.
CONTROLS: tuple[tuple[str, str], ...] = (
    ("Approve", "approved"),
    ("Reject", "rejected"),
    ("Wrong timing", "wrong_timing"),
    ("Wrong company", "wrong_company"),
    ("Wrong buyer", "wrong_buyer"),
    ("Already known", "already_known"),
)

_TIER_COLOUR = {"A": "good", "B": "accent", "C": "default"}


def _score_column(label: str, value: int, threshold: int) -> dict[str, Any]:
    return {
        "type": "Column",
        "width": "stretch",
        "items": [
            {
                "type": "TextBlock",
                "text": label,
                "size": "Small",
                "isSubtle": True,
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "text": str(value),
                "size": "ExtraLarge",
                "weight": "Bolder",
                "color": "good" if value >= threshold else "warning",
                "spacing": "None",
            },
        ],
    }


def build_card(
    dossier: LeadDossier,
    *,
    thresholds: tuple[int, int, int] = (80, 65, 80),
    requires_manual_review: bool = False,
    max_evidence_links: int = 6,
) -> dict[str, Any]:
    """Build the Adaptive Card payload for one lead."""
    fit_t, intent_t, conf_t = thresholds
    body: list[dict[str, Any]] = []

    body.append(
        {
            "type": "TextBlock",
            "text": f"{dossier.company_name} — Intent Tier {dossier.tier or '—'}",
            "size": "Large",
            "weight": "Bolder",
            "wrap": True,
            "color": _TIER_COLOUR.get(dossier.tier, "default"),
        }
    )
    buyer_line = (
        f"Primary buyer: [{dossier.buyer_name}]({dossier.buyer_linkedin_url}), "
        f"{dossier.buyer_title}"
        if dossier.buyer_linkedin_url
        else f"Primary buyer: {dossier.buyer_name}"
    )
    body.append(
        {
            "type": "TextBlock",
            "text": f"{buyer_line}  ·  {dossier.segment}  ·  {dossier.company_domain}",
            "wrap": True,
            "spacing": "None",
            "isSubtle": True,
        }
    )

    body.append(
        {
            "type": "ColumnSet",
            "columns": [
                _score_column("ICP fit", dossier.fit_score, fit_t),
                _score_column("Intent", dossier.intent_score, intent_t),
                _score_column("Confidence", dossier.confidence_score, conf_t),
            ],
        }
    )

    if requires_manual_review:
        body.append(
            {
                "type": "TextBlock",
                "text": "⚠︎ Supervised period — confirm the evidence before outreach.",
                "wrap": True,
                "color": "warning",
                "size": "Small",
            }
        )

    # An engagement lead leads with what they said. Burying a live quote
    # under score tiles wastes the only thing that makes this lead warm.
    if dossier.engagement_quote or dossier.engagement_label:
        age = (
            f" · {dossier.engagement_days_ago}d ago"
            if dossier.engagement_days_ago is not None
            else ""
        )
        text = f"**They came to you** — {dossier.engagement_label}{age}\n\n"
        if dossier.engagement_quote:
            text += f"> {dossier.engagement_quote}\n\n"
        if dossier.engagement_url:
            text += f"[Open the thread]({dossier.engagement_url})"
        body.append(
            {
                "type": "TextBlock",
                "text": text,
                "wrap": True,
                "spacing": "Medium",
            }
        )

    if dossier.why_now:
        body.append(
            {"type": "TextBlock", "text": "**Why now**", "wrap": True, "spacing": "Medium"}
        )
        body.append(
            {
                "type": "TextBlock",
                "text": "\n".join(f"- {line}" for line in dossier.why_now),
                "wrap": True,
                "spacing": "None",
            }
        )

    facts = [
        {"title": "Active roles", "value": str(dossier.active_role_count)},
        {"title": "Relevant roles", "value": str(dossier.relevant_role_count)},
        {
            "title": "Hiring change",
            "value": (
                f"{dossier.hiring_change_pct:+.0f}% ({dossier.hiring_change_direction})"
                if dossier.hiring_change_pct is not None
                else dossier.hiring_change_direction
            ),
        },
        {"title": "Roles seen", "value": f"{dossier.roles_first_seen} → {dossier.roles_last_seen}"},
    ]
    if dossier.countries:
        facts.append({"title": "Countries", "value": ", ".join(dossier.countries)})
    if dossier.internal_recruiters is not None:
        facts.append(
            {"title": "Internal recruiters", "value": str(dossier.internal_recruiters)}
        )
    if dossier.trigger:
        facts.append({"title": "Trigger", "value": f"{dossier.trigger} ({dossier.trigger_date})"})
    facts.append({"title": "Recheck on", "value": dossier.recheck_on})
    body.append({"type": "FactSet", "facts": facts, "spacing": "Medium"})

    if dossier.likely_problem:
        body.append(
            {
                "type": "TextBlock",
                "text": f"**Likely problem**\n\n{dossier.likely_problem}",
                "wrap": True,
                "spacing": "Medium",
            }
        )
    if dossier.outreach_angle:
        body.append(
            {
                "type": "TextBlock",
                "text": f"**Best TaaSFlow angle**\n\n{dossier.outreach_angle}",
                "wrap": True,
            }
        )

    links = [
        f"[{c.label or c.source}]({c.url})"
        for c in dossier.citations[:max_evidence_links]
        if c.url
    ]
    if links:
        body.append(
            {
                "type": "TextBlock",
                "text": "**Evidence**\n\n" + " · ".join(links),
                "wrap": True,
                "spacing": "Medium",
            }
        )

    caveats: list[str] = []
    if dossier.contradictory_evidence:
        caveats += [
            f"Contradicting: [{c.label or c.source}]({c.url})"
            for c in dossier.contradictory_evidence[:3]
        ]
    caveats += [f"Unverified: {note}" for note in dossier.could_not_verify[:3]]
    caveats += [f"Check: {note}" for note in dossier.validation_notes[:3]]
    if caveats:
        body.append(
            {
                "type": "TextBlock",
                "text": "**What we could not confirm**\n\n"
                + "\n".join(f"- {c}" for c in caveats),
                "wrap": True,
                "size": "Small",
                "isSubtle": True,
            }
        )

    # -- how to reach them -------------------------------------------------
    # On a LinkedIn-only channel the route in belongs on the card. A verified
    # hiring problem you cannot open a conversation about is a research note.
    reach_bits: list[str] = []
    if dossier.buyer_connection_degree:
        reach_bits.append(f"{dossier.buyer_connection_degree}° connection")
    if dossier.buyer_mutual_connections:
        reach_bits.append(f"{dossier.buyer_mutual_connections} mutual connections")
    if dossier.buyer_last_active_days is not None:
        reach_bits.append(f"last active {dossier.buyer_last_active_days} days ago")
    if reach_bits or dossier.buyer_opening_move:
        text = "**How to reach them**\n\n"
        if reach_bits:
            text += " · ".join(reach_bits) + "\n\n"
        if dossier.buyer_opening_move:
            text += f"Opening move: {dossier.buyer_opening_move}"
        if dossier.buyer_recent_post_url:
            summary = dossier.buyer_recent_post_summary or "recent post"
            text += f" — [{summary[:80]}]({dossier.buyer_recent_post_url})"
        body.append(
            {"type": "TextBlock", "text": text, "wrap": True, "spacing": "Medium"}
        )

    if dossier.recommended_action:
        body.append(
            {
                "type": "TextBlock",
                "text": f"**Recommended action**\n\n{dossier.recommended_action}",
                "wrap": True,
                "spacing": "Medium",
            }
        )
    if dossier.secondary_buyers:
        body.append(
            {
                "type": "TextBlock",
                "text": "Buying committee: "
                + ", ".join(
                    f"{p['name']} ({p['title']})" for p in dossier.secondary_buyers
                ),
                "wrap": True,
                "size": "Small",
                "isSubtle": True,
                "spacing": "None",
            }
        )

    actions = [
        {
            "type": "Action.Submit",
            "title": title,
            "data": {
                "action": "intent_queue_feedback",
                "outcome": outcome,
                "domain": dossier.company_domain,
                "buyer_linkedin_url": dossier.buyer_linkedin_url,
            },
        }
        for title, outcome in CONTROLS
    ]

    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": ADAPTIVE_CARD_VERSION,
        "body": body,
        "actions": actions,
        "msteams": {"width": "Full"},
    }


def build_message(cards: list[dict[str, Any]], summary: str = "") -> dict[str, Any]:
    """Wrap cards in the message envelope the Teams webhook expects."""
    attachments = [
        {"contentType": CARD_CONTENT_TYPE, "contentUrl": None, "content": card}
        for card in cards
    ]
    message: dict[str, Any] = {"type": "message", "attachments": attachments}
    if summary:
        message["summary"] = summary
    return message


def build_empty_cycle_card(summary: str, as_of: str) -> dict[str, Any]:
    """The card sent when nothing passed.  Scarcity is a result, not a failure."""
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": ADAPTIVE_CARD_VERSION,
        "body": [
            {
                "type": "TextBlock",
                "text": "TaaSFlow Buyer Intent Queue — no accounts cleared the bar",
                "size": "Large",
                "weight": "Bolder",
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "text": f"{as_of} · {summary}",
                "wrap": True,
                "isSubtle": True,
            },
            {
                "type": "TextBlock",
                "text": "No lead met the ICP fit, intent and confidence thresholds "
                "this cycle. Nothing was manufactured to fill the queue.",
                "wrap": True,
            },
        ],
    }
