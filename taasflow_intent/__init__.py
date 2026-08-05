"""TaaSFlow Buyer Intent Queue — an account-first intent engine.

The engine finds companies with a verified hiring problem, then picks the right
buyer inside them.  It scores fit, intent and confidence separately, refuses to
manufacture leads to hit a quota, and attaches citable evidence to everything
it claims.

Typical use::

    from datetime import date
    from taasflow_intent import EngineConfig, load_accounts, run_cycle

    result = run_cycle(load_accounts("accounts.json"), EngineConfig(),
                       as_of=date.today())
    print(result.summary())
"""

from taasflow_intent.config import (
    CONFIDENCE_WEIGHTS,
    FIT_WEIGHTS,
    INTENT_WEIGHTS,
    EngineConfig,
    SegmentConfig,
    Thresholds,
)
from taasflow_intent.evidence import LeadDossier, build_dossier
from taasflow_intent.loader import load_accounts, parse_account
from taasflow_intent.models import (
    Account,
    Company,
    Disposition,
    Evidence,
    IntentTier,
    JobOpening,
    Person,
    ScoredAccount,
    Signal,
    SourceKind,
    Tier,
)
from taasflow_intent.pipeline import CycleResult, evaluate_account, run_cycle

__all__ = [
    "Account",
    "Company",
    "CycleResult",
    "Disposition",
    "EngineConfig",
    "Evidence",
    "IntentTier",
    "JobOpening",
    "LeadDossier",
    "Person",
    "ScoredAccount",
    "SegmentConfig",
    "Signal",
    "SourceKind",
    "Thresholds",
    "Tier",
    "FIT_WEIGHTS",
    "INTENT_WEIGHTS",
    "CONFIDENCE_WEIGHTS",
    "build_dossier",
    "evaluate_account",
    "load_accounts",
    "parse_account",
    "run_cycle",
]

__version__ = "0.1.0"
