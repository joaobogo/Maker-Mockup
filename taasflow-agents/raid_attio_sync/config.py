"""Config loading. Everything tunable lives in config/, nothing in the run."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from .model import normalize_client, client_segments

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent


class ConfigError(RuntimeError):
    pass


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    def __init__(self, data: dict[str, Any], clients: dict[str, Any], root: Path):
        self.data = data
        self.root = root
        self._clients_doc = clients
        self._index = self._build_client_index(clients)

    # ---------- loading ----------

    @classmethod
    def load(
        cls,
        config_path: str | os.PathLike | None = None,
        clients_path: str | os.PathLike | None = None,
        overrides: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> "Config":
        root = Path(root) if root else PROJECT_ROOT
        config_path = Path(config_path) if config_path else root / "config" / "config.json"
        clients_path = Path(clients_path) if clients_path else root / "config" / "clients.json"

        if not config_path.exists():
            raise ConfigError(f"config not found: {config_path}")
        data = json.loads(config_path.read_text())
        clients = json.loads(clients_path.read_text()) if clients_path.exists() else {"clients": {}}

        if overrides:
            data = _deep_merge(data, overrides)

        env_workbook = os.environ.get("RAID_WORKBOOK_PATH")
        if env_workbook:
            data["workbook_path"] = env_workbook

        return cls(data, clients, root)

    # ---------- accessors ----------

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    @property
    def workbook_path(self) -> Path:
        return Path(os.path.expanduser(str(self.data["workbook_path"]))).resolve()

    @property
    def state_dir(self) -> Path:
        raw = self.data["paths"]["state_dir"]
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = self.root / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def export_path(self) -> Path:
        return Path(os.path.expanduser(self.data["paths"]["export"]))

    @property
    def dry_run(self) -> bool:
        return bool(self.data.get("dry_run", True))

    @property
    def status_cfg(self) -> dict:
        return self.data["status"]

    @property
    def attio_cfg(self) -> dict:
        return self.data["attio"]

    @property
    def conflict_rules(self) -> dict:
        return self.data["conflict_rules"]

    def attio_field_writable(self, api_field: str) -> bool:
        return api_field in self.attio_cfg.get("updatable_fields", [])

    # ---------- client resolution ----------

    @staticmethod
    def _build_client_index(clients_doc: dict) -> dict[str, dict]:
        index: dict[str, dict] = {}
        for name, entry in (clients_doc.get("clients") or {}).items():
            record = dict(entry or {})
            record.setdefault("record_id", None)
            record["client_key"] = name
            keys = [name, *(record.get("aliases") or [])]
            for key in keys:
                # Index the full header and the most specific segment only.
                # Registering the *first* segment would make a bare agency name
                # ('MARKET MOVERS') resolve to whichever sub-account happened to
                # be listed first ('MARKET MOVERS / COGENT LAW' -> Cogent Law),
                # silently linking agency-level work to one client's record.
                for candidate in client_segments(key)[:2]:
                    # A more specific mapping already claimed this key: keep it.
                    index.setdefault(candidate, record)
            index.setdefault(normalize_client(name), record)
        return index

    def resolve_client(self, client: str) -> dict | None:
        """Resolve a client header to its Attio record, most specific segment first."""
        for candidate in client_segments(client):
            hit = self._index.get(candidate)
            if hit:
                return hit
        return None

    def client_record_id(self, client: str) -> str | None:
        entry = self.resolve_client(client)
        return (entry or {}).get("record_id")

    @property
    def clients_object(self) -> str:
        return self._clients_doc.get("object") or self.attio_cfg["object"]

    @property
    def clients_object_id(self) -> str | None:
        return self._clients_doc.get("object_id") or self.attio_cfg.get("object_id")

    def unresolved_clients(self, clients: list[str]) -> list[str]:
        missing = []
        for client in clients:
            if client and not self.client_record_id(client):
                missing.append(client)
        return sorted(set(missing))
