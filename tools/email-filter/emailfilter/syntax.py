"""Syntax validation and normalisation for bulk email lists.

This is deliberately *not* a full RFC 5322 parser. RFC 5322 permits quoted
local parts, comments and folded whitespace, none of which survive a real
mail submission path in bulk outreach. What we implement is the practical
intersection that every large mailbox provider actually accepts, which is
what matters when the goal is "will this address take delivery".
"""

from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

MAX_LOCAL_LEN = 64
MAX_DOMAIN_LEN = 253
MAX_TOTAL_LEN = 254

# RFC 5322 "atext" plus dot, which is the unquoted local part alphabet.
_ATEXT = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "!#$%&'*+-/=?^_`{|}~"
)
_LOCAL_ALPHABET = _ATEXT | {"."}

# Whitespace and invisible characters that routinely survive a CSV export.
_INVISIBLE = " ​‌‍⁠﻿"
_STRIP_CHARS = " \t\r\n" + _INVISIBLE

# Punctuation picked up by scrapers: "sales@acme.com." or ("jane@acme.com").
# The two sets are deliberately different. A leading dot is a genuine syntax
# error and must survive to be reported, and a trailing bracket has to survive
# so that an IP-literal domain is still recognisable as one.
_LEADING_JUNK = "\"'(["
_TRAILING_JUNK = ".,;:\"')"

_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE = re.compile(r"^(xn--[a-z0-9-]{2,59}|[a-z]{2,63})$")
_IP_LITERAL_RE = re.compile(r"^\[.*\]$")


class SyntaxResult(NamedTuple):
    """Outcome of normalising and syntax-checking one raw address."""

    ok: bool
    email: str  # normalised address ("" when unparseable)
    local: str
    domain: str
    reason: str  # "" when ok, else a stable machine-readable code

    @property
    def is_valid(self) -> bool:
        return self.ok


# Stable reason codes. Kept as constants so the report can group on them.
R_EMPTY = "empty"
R_NO_AT = "no_at_sign"
R_MULTI_AT = "multiple_at_signs"
R_WHITESPACE = "internal_whitespace"
R_CONTROL = "control_character"
R_NON_ASCII_LOCAL = "non_ascii_local_part"
R_LOCAL_EMPTY = "empty_local_part"
R_LOCAL_TOO_LONG = "local_part_too_long"
R_LOCAL_BAD_CHAR = "illegal_local_character"
R_LOCAL_DOT_EDGE = "local_part_leading_or_trailing_dot"
R_LOCAL_DOUBLE_DOT = "local_part_consecutive_dots"
R_DOMAIN_EMPTY = "empty_domain"
R_DOMAIN_TOO_LONG = "domain_too_long"
R_DOMAIN_IP_LITERAL = "ip_literal_domain"
R_DOMAIN_NO_DOT = "domain_missing_tld"
R_DOMAIN_BAD_LABEL = "illegal_domain_label"
R_DOMAIN_BAD_TLD = "illegal_tld"
R_DOMAIN_IDNA = "undecodable_internationalised_domain"
R_TOO_LONG = "address_too_long"


def normalise_raw(raw: str) -> str:
    """Clean up an address as it came out of a spreadsheet.

    Handles the wrappers that show up constantly in scraped and exported
    lists: ``mailto:`` prefixes, ``<>`` angle brackets, non-breaking spaces,
    and trailing sentence punctuation.
    """
    if not raw:
        return ""
    value = raw.strip(_STRIP_CHARS)
    if not value:
        return ""

    # "Jane Doe <jane@acme.com>" -> "jane@acme.com"
    if "<" in value and ">" in value:
        start = value.rfind("<")
        end = value.find(">", start)
        if end > start:
            value = value[start + 1 : end]

    value = value.strip(_STRIP_CHARS)
    if value[:7].lower() == "mailto:":
        value = value[7:]

    value = value.strip(_STRIP_CHARS)
    value = value.lstrip(_LEADING_JUNK).rstrip(_TRAILING_JUNK)
    return value.strip(_STRIP_CHARS)


def _check_local(local: str) -> str:
    if not local:
        return R_LOCAL_EMPTY
    if len(local) > MAX_LOCAL_LEN:
        return R_LOCAL_TOO_LONG
    if local[0] == "." or local[-1] == ".":
        return R_LOCAL_DOT_EDGE
    if ".." in local:
        return R_LOCAL_DOUBLE_DOT
    if not local.isascii():
        return R_NON_ASCII_LOCAL
    for char in local:
        if char not in _LOCAL_ALPHABET:
            return R_LOCAL_BAD_CHAR
    return ""


def _encode_idna(domain: str) -> tuple[str, str]:
    """Return (ascii_domain, reason). Reason is non-empty on failure."""
    if domain.isascii():
        return domain, ""
    try:
        # Encode label-by-label: str.encode("idna") rejects perfectly good
        # domains that contain an already-punycoded label.
        labels = []
        for label in domain.split("."):
            if label.isascii():
                labels.append(label)
            else:
                labels.append(label.encode("idna").decode("ascii"))
        return ".".join(labels), ""
    except (UnicodeError, UnicodeDecodeError):
        return "", R_DOMAIN_IDNA


def _check_domain(domain: str) -> str:
    if not domain:
        return R_DOMAIN_EMPTY
    if _IP_LITERAL_RE.match(domain):
        # Syntactically legal, never a real bulk-outreach recipient.
        return R_DOMAIN_IP_LITERAL
    if len(domain) > MAX_DOMAIN_LEN:
        return R_DOMAIN_TOO_LONG
    if "." not in domain:
        return R_DOMAIN_NO_DOT
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return R_DOMAIN_BAD_LABEL

    labels = domain.split(".")
    for label in labels:
        if not _LABEL_RE.match(label):
            return R_DOMAIN_BAD_LABEL
    if not _TLD_RE.match(labels[-1]):
        return R_DOMAIN_BAD_TLD
    return ""


def validate(raw: str, *, lowercase_local: bool = True) -> SyntaxResult:
    """Normalise and syntax-check a single raw address.

    ``lowercase_local`` defaults to True. Local parts are formally
    case-sensitive, but every major provider treats them case-insensitively
    and lowercasing makes deduplication behave sanely across a merged list.
    """
    value = normalise_raw(raw)
    if not value:
        return SyntaxResult(False, "", "", "", R_EMPTY)

    value = unicodedata.normalize("NFKC", value)

    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return SyntaxResult(False, "", "", "", R_CONTROL)
    if any(c.isspace() for c in value):
        return SyntaxResult(False, "", "", "", R_WHITESPACE)

    at_count = value.count("@")
    if at_count == 0:
        return SyntaxResult(False, "", "", "", R_NO_AT)
    if at_count > 1:
        return SyntaxResult(False, "", "", "", R_MULTI_AT)

    local, _, domain = value.partition("@")
    domain = domain.rstrip(".").lower()  # a trailing root dot is legal, drop it

    reason = _check_local(local)
    if reason:
        return SyntaxResult(False, "", local, domain, reason)

    domain, reason = _encode_idna(domain)
    if reason:
        return SyntaxResult(False, "", local, "", reason)

    reason = _check_domain(domain)
    if reason:
        return SyntaxResult(False, "", local, domain, reason)

    if lowercase_local:
        local = local.lower()

    email = f"{local}@{domain}"
    if len(email) > MAX_TOTAL_LEN:
        return SyntaxResult(False, "", local, domain, R_TOO_LONG)

    return SyntaxResult(True, email, local, domain, "")


def dedupe_key(local: str, domain: str, *, aggressive: bool = False) -> str:
    """Key used to collapse duplicate rows.

    With ``aggressive`` enabled, provider-specific aliasing is folded in:
    plus-tags are dropped everywhere, and dots are dropped for the Gmail
    address family. This finds more duplicates but treats
    ``j.doe@gmail.com`` and ``jdoe@gmail.com`` as one lead, so it is
    opt-in.
    """
    if not aggressive:
        return f"{local}@{domain}"

    base = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        base = base.replace(".", "")
        domain = "gmail.com"
    return f"{base}@{domain}"
