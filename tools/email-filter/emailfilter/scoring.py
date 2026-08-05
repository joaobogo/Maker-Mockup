"""Turn the collected signals into a confidence score and a routing bucket.

The score answers one question: how likely is this address to accept mail?
The bucket answers a different one: what should we spend on it next? They
are kept separate on purpose. A ``sales@`` alias at a healthy domain is very
likely to accept mail and still worth nothing to an outbound campaign, and
conflating those two judgements is how prefilters end up either burning
budget or deleting revenue.
"""

from __future__ import annotations

from dataclasses import dataclass

from .classify import Classification
from .resolve import (
    STATUS_A_FALLBACK,
    STATUS_MX_OK,
    STATUS_NO_MAIL,
    STATUS_NULL_MX,
    STATUS_NXDOMAIN,
    STATUS_UNKNOWN,
)

# Where each address goes next.
BUCKET_REJECT = "reject"  # do not pay to verify, do not mail
BUCKET_VERIFY = "verify"  # send to the paid verification vendor
BUCKET_REVIEW = "review"  # probable typo; needs a correction decision

# Base score by domain status. Deliberately conservative: nothing short of a
# real SMTP conversation justifies a score above the mid-80s.
_BASE_SCORE = {
    STATUS_MX_OK: 80,
    STATUS_A_FALLBACK: 60,
    STATUS_UNKNOWN: 45,
    STATUS_NO_MAIL: 5,
    STATUS_NULL_MX: 2,
    STATUS_NXDOMAIN: 0,
}

# Reason codes, stable enough to group on in the report.
REASON_SYNTAX = "syntax"
REASON_DUPLICATE = "duplicate"
REASON_NO_DOMAIN = "domain_does_not_exist"
REASON_NULL_MX = "domain_refuses_mail"
REASON_NO_MAIL = "domain_has_no_mail_exchanger"
REASON_DISPOSABLE = "disposable_domain"
REASON_ROLE = "role_account"
REASON_FREE = "free_provider"
REASON_TYPO = "probable_domain_typo"
REASON_LOW_SCORE = "below_score_threshold"
REASON_DELIVERABLE = "domain_accepts_mail"
REASON_UNKNOWN = "domain_status_unknown"


@dataclass(slots=True)
class Policy:
    """Knobs controlling what gets dropped rather than paid for.

    The defaults are tuned for the common case: spend vendor credits on
    anything that might convert, drop only what is provably worthless.
    """

    reject_below: int = 30
    drop_disposable: bool = True
    drop_role: bool = False
    drop_free: bool = False
    review_typos: bool = True
    # Unknown-status domains cost vendor credits with no guarantee. Dropping
    # them is available but off by default, because a resolver hiccup is not
    # evidence about a lead.
    drop_unknown: bool = False


@dataclass(slots=True)
class Verdict:
    score: int
    bucket: str
    reason: str


def score_address(
    *,
    syntax_ok: bool,
    syntax_reason: str,
    classification: Classification,
    domain_status: str,
    policy: Policy,
) -> Verdict:
    """Combine every signal for one address into a final verdict."""
    if not syntax_ok:
        return Verdict(0, BUCKET_REJECT, f"{REASON_SYNTAX}:{syntax_reason}")

    score = _BASE_SCORE.get(domain_status, _BASE_SCORE[STATUS_UNKNOWN])

    # Hard domain-level facts. Nothing downstream can rescue these.
    if domain_status == STATUS_NXDOMAIN:
        return Verdict(score, BUCKET_REJECT, REASON_NO_DOMAIN)
    if domain_status == STATUS_NULL_MX:
        return Verdict(score, BUCKET_REJECT, REASON_NULL_MX)
    if domain_status == STATUS_NO_MAIL:
        return Verdict(score, BUCKET_REJECT, REASON_NO_MAIL)

    # A typosquatted domain usually resolves and often has working MX, so the
    # DNS layer says "fine" while the intended recipient is not there. Treat
    # the suggestion as the stronger signal.
    if classification.typo_suggestion:
        score = min(score, 25)
        if policy.review_typos:
            return Verdict(score, BUCKET_REVIEW, REASON_TYPO)
        return Verdict(score, BUCKET_REJECT, REASON_TYPO)

    if classification.is_disposable:
        if policy.drop_disposable:
            return Verdict(min(score, 15), BUCKET_REJECT, REASON_DISPOSABLE)
        # Kept on request. The mailbox does accept mail today, it just will
        # not exist tomorrow, so it is penalised rather than capped -- a cap
        # would silently re-reject it via the score threshold and make
        # --keep-disposable do nothing.
        score = max(score - 20, 0)

    if classification.is_role:
        # No score penalty. A role mailbox at a healthy domain is highly
        # likely to accept mail; that it is worth little to an outbound
        # campaign is a separate judgement, expressed by --drop-role and by
        # the "role" flag on the output row.
        if policy.drop_role:
            return Verdict(score, BUCKET_REJECT, REASON_ROLE)

    if classification.is_free and policy.drop_free:
        return Verdict(score, BUCKET_REJECT, REASON_FREE)

    if domain_status == STATUS_UNKNOWN and policy.drop_unknown:
        return Verdict(score, BUCKET_REJECT, REASON_UNKNOWN)

    if score < policy.reject_below:
        return Verdict(score, BUCKET_REJECT, REASON_LOW_SCORE)

    if domain_status == STATUS_UNKNOWN:
        return Verdict(score, BUCKET_VERIFY, REASON_UNKNOWN)
    if classification.is_role:
        return Verdict(score, BUCKET_VERIFY, REASON_ROLE)
    return Verdict(score, BUCKET_VERIFY, REASON_DELIVERABLE)


def duplicate_verdict() -> Verdict:
    return Verdict(0, BUCKET_REJECT, REASON_DUPLICATE)
