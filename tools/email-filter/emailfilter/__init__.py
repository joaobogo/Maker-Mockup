"""emailfilter — a zero-dependency prefilter for bulk email lists.

Removes what is provably undeliverable before a paid verification vendor
ever sees it: syntax failures, duplicates, non-existent domains, domains
with no mail exchanger, throwaway-mailbox providers and probable typos.
Everything that survives is scored and handed on for real SMTP verification.

Typical use::

    python -m emailfilter filter leads.csv -o out/

The design constraint is scale: ten million addresses collapse to a few
hundred thousand distinct domains, so all network work happens per domain,
is cached in SQLite, and is resumable.
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
