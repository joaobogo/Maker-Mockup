"""Domain and local-part classification: disposable, free, role, typo.

Everything here is offline and costs no network round trips, so it runs on
every row before any DNS work happens.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"

# Domains that a one-character slip turns into a dead end. Kept to high-volume
# consumer providers, where typo rates are highest and the correction is
# unambiguous.
TYPO_TARGETS = (
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "hotmail.com",
    "outlook.com",
    "live.com",
    "aol.com",
    "icloud.com",
    "me.com",
    "msn.com",
    "comcast.net",
    "verizon.net",
    "att.net",
    "sbcglobal.net",
    "bellsouth.net",
    "protonmail.com",
    "proton.me",
    "zoho.com",
    "gmx.com",
    "mail.com",
    "yandex.com",
    "qq.com",
    "163.com",
)


def _load_list(path: Path) -> frozenset[str]:
    if not path.exists():
        return frozenset()
    entries = set()
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip().lower()
            if line and not line.startswith("#"):
                entries.add(line)
    return frozenset(entries)


@lru_cache(maxsize=1)
def disposable_domains() -> frozenset[str]:
    return _load_list(DATA_DIR / "disposable_domains.txt")


@lru_cache(maxsize=1)
def free_providers() -> frozenset[str]:
    return _load_list(DATA_DIR / "free_providers.txt")


@lru_cache(maxsize=1)
def role_local_parts() -> frozenset[str]:
    return _load_list(DATA_DIR / "role_local_parts.txt")


def damerau_levenshtein_within(a: str, b: str, limit: int = 1) -> bool:
    """True when the edit distance between ``a`` and ``b`` is <= ``limit``.

    Optimised for the ``limit == 1`` case we care about: a length gap wider
    than the limit is rejected before any real work happens.
    """
    if abs(len(a) - len(b)) > limit:
        return False
    if a == b:
        return True
    if limit < 1:
        return False

    if len(a) == len(b):
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        if len(diffs) == 1:
            return True  # one substitution
        if len(diffs) == 2 and diffs[1] == diffs[0] + 1:
            i, j = diffs  # adjacent transposition
            return a[i] == b[j] and a[j] == b[i]
        return False

    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    for i in range(len(longer)):
        if longer[:i] + longer[i + 1 :] == shorter:
            return True  # single insertion / deletion
    return False


def suggest_domain(domain: str) -> str:
    """Return a likely intended domain, or "" when the domain looks fine.

    Only fires for near-misses against the high-volume consumer providers.
    A domain that is already one of them is never "corrected".
    """
    if domain in TYPO_TARGETS or domain in free_providers():
        return ""
    for target in TYPO_TARGETS:
        if damerau_levenshtein_within(domain, target, 1):
            return target
    return ""


@dataclass(slots=True)
class Classification:
    """Offline signals for one address."""

    is_disposable: bool = False
    is_free: bool = False
    is_role: bool = False
    typo_suggestion: str = ""

    @property
    def flags(self) -> str:
        """Compact pipe-joined flag string for the output CSV."""
        parts = []
        if self.is_disposable:
            parts.append("disposable")
        if self.is_free:
            parts.append("free")
        if self.is_role:
            parts.append("role")
        if self.typo_suggestion:
            parts.append(f"typo->{self.typo_suggestion}")
        return "|".join(parts)


def classify(local: str, domain: str, *, detect_typos: bool = True) -> Classification:
    """Apply all offline checks to one normalised address."""
    return Classification(
        is_disposable=domain in disposable_domains(),
        is_free=domain in free_providers(),
        is_role=local.split("+", 1)[0] in role_local_parts(),
        typo_suggestion=suggest_domain(domain) if detect_typos else "",
    )
