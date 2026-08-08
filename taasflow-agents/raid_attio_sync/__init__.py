"""raid-attio-sync — nightly reconcile of the RAID workbook and Attio (Bot 5)."""

from .config import Config, ConfigError
from .engine import RunResult, SyncEngine

__all__ = ["Config", "ConfigError", "SyncEngine", "RunResult"]
__version__ = "1.0.0"
