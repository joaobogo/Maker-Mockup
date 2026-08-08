"""Attio API access.

Two transports with the same surface: `AttioClient` talks to the real API,
`InMemoryAttio` is a working fake used by the tests and by `--mock` runs so the
whole pipeline can be exercised without an API key or a live workspace.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import urllib.error
import urllib.request
from typing import Any

from .model import to_date, to_datetime


class AttioError(RuntimeError):
    pass


class AttioAuthError(AttioError):
    pass


def normalize_task(raw: dict) -> dict:
    """Flatten an Attio task payload into the shape the rest of the code uses.

    Accepts both the v2 API shape (nested `id`, `content_plaintext`) and the
    already-flat shape used by fixtures.
    """
    if "task_id" in raw and "id" not in raw:
        task = dict(raw)
    else:
        ident = raw.get("id") or {}
        task = {
            "task_id": ident.get("task_id") if isinstance(ident, dict) else ident,
            "content": raw.get("content_plaintext") or raw.get("content") or "",
            "deadline_at": raw.get("deadline_at"),
            "is_completed": bool(raw.get("is_completed")),
            "created_at": raw.get("created_at"),
            "updated_at": raw.get("updated_at"),
            "assignees": raw.get("assignees") or [],
            "linked_records": [
                {
                    "object_id": lr.get("target_object_id") or lr.get("object_id"),
                    "record_id": lr.get("target_record_id") or lr.get("record_id"),
                }
                for lr in (raw.get("linked_records") or [])
            ],
        }
    task.setdefault("content", "")
    task.setdefault("is_completed", False)
    task.setdefault("linked_records", [])
    task.setdefault("assignees", [])
    return task


def task_modified_at(task: dict) -> _dt.datetime | None:
    return to_datetime(task.get("updated_at") or task.get("created_at"))


def deadline_payload(due: _dt.date | None) -> str | None:
    if due is None:
        return None
    return f"{due.isoformat()}T00:00:00.000Z"


class AttioClient:
    def __init__(self, base_url: str, api_key: str, timeout: int = 30):
        if not api_key:
            raise AttioAuthError("no Attio API key")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    @classmethod
    def from_config(cls, cfg) -> "AttioClient":
        attio = cfg.attio_cfg
        key = os.environ.get(attio["api_key_env"], "")
        if not key:
            raise AttioAuthError(
                f"{attio['api_key_env']} is not set. Export the Attio API key, or run with --mock."
            )
        return cls(attio["base_url"], key)

    # ---------- transport ----------

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        url = f"{self.base_url}{path}"
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", f"Bearer {self.api_key}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:600]
            if exc.code in (401, 403):
                raise AttioAuthError(f"{exc.code} from Attio: {detail}") from exc
            raise AttioError(f"{method} {path} -> {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise AttioError(f"{method} {path} failed: {exc.reason}") from exc
        return json.loads(text) if text else {}

    # ---------- tasks ----------

    def list_tasks(self, page_limit: int = 500) -> list[dict]:
        tasks: list[dict] = []
        offset = 0
        while True:
            page = self._request("GET", f"/tasks?limit={page_limit}&offset={offset}")
            batch = page.get("data") or []
            tasks.extend(normalize_task(t) for t in batch)
            if len(batch) < page_limit:
                break
            offset += page_limit
        return tasks

    def create_task(
        self,
        content: str,
        deadline_at: _dt.date | None = None,
        linked_record_id: str | None = None,
        linked_object: str | None = None,
        assignees: list[str] | None = None,
        is_completed: bool = False,
    ) -> dict:
        data: dict[str, Any] = {
            "content": content,
            "format": "plaintext",
            "is_completed": is_completed,
            "deadline_at": deadline_payload(deadline_at),
            "linked_records": [],
            "assignees": [
                {"referenced_actor_type": "workspace-member", "referenced_actor_id": a}
                for a in (assignees or [])
            ],
        }
        if linked_record_id and linked_object:
            data["linked_records"] = [
                {"target_object": linked_object, "target_record_id": linked_record_id}
            ]
        result = self._request("POST", "/tasks", {"data": data})
        return normalize_task(result.get("data") or result)

    def update_task(self, task_id: str, **fields) -> dict:
        payload = {k: v for k, v in fields.items() if v is not None}
        if "deadline_at" in payload and isinstance(payload["deadline_at"], _dt.date):
            payload["deadline_at"] = deadline_payload(payload["deadline_at"])
        result = self._request("PATCH", f"/tasks/{task_id}", {"data": payload})
        return normalize_task(result.get("data") or result)


class InMemoryAttio:
    """A working stand-in for the API. Same methods, no network."""

    def __init__(self, tasks: list[dict] | None = None, persist_path=None):
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self._counter = 0
        # When set, writes are saved back so repeated CLI runs behave like a real
        # workspace instead of resetting to the seed on every invocation.
        self.persist_path = persist_path
        for task in tasks or []:
            normalized = normalize_task(task)
            self.tasks[normalized["task_id"]] = normalized
        for key in self.tasks:
            if key.startswith("tsk-") and key[4:].isdigit():
                self._counter = max(self._counter, int(key[4:]))

    def _persist(self) -> None:
        if not self.persist_path:
            return
        import json as _json
        from pathlib import Path as _Path

        _Path(self.persist_path).write_text(
            _json.dumps({"tasks": list(self.tasks.values())}, indent=2, default=str)
        )

    def _next_id(self) -> str:
        self._counter += 1
        return f"tsk-{self._counter:08d}"

    def list_tasks(self, page_limit: int = 500) -> list[dict]:
        self.calls.append(("list_tasks", {}))
        return [dict(t) for t in self.tasks.values()]

    def create_task(
        self,
        content: str,
        deadline_at: _dt.date | None = None,
        linked_record_id: str | None = None,
        linked_object: str | None = None,
        assignees: list[str] | None = None,
        is_completed: bool = False,
    ) -> dict:
        task_id = self._next_id()
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        task = normalize_task(
            {
                "task_id": task_id,
                "content": content,
                "deadline_at": deadline_payload(deadline_at),
                "is_completed": is_completed,
                "created_at": now,
                "updated_at": now,
                "assignees": list(assignees or []),
                "linked_records": (
                    [{"object_id": linked_object, "record_id": linked_record_id}]
                    if linked_record_id
                    else []
                ),
            }
        )
        self.tasks[task_id] = task
        self.calls.append(("create_task", {"content": content}))
        self._persist()
        return dict(task)

    def update_task(self, task_id: str, **fields) -> dict:
        if task_id not in self.tasks:
            raise AttioError(f"no such task: {task_id}")
        task = self.tasks[task_id]
        for key, value in fields.items():
            if value is None:
                continue
            if key == "deadline_at" and isinstance(value, _dt.date):
                value = deadline_payload(value)
            task[key] = value
        task["updated_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
        self.calls.append(("update_task", {"task_id": task_id, **fields}))
        self._persist()
        return dict(task)

    @property
    def write_calls(self) -> list[tuple[str, dict]]:
        return [c for c in self.calls if c[0] in ("create_task", "update_task")]


def filter_recent(tasks: list[dict], hours: int, now: _dt.datetime | None = None) -> list[dict]:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    cutoff = now - _dt.timedelta(hours=hours)
    out = []
    for task in tasks:
        modified = task_modified_at(task)
        if modified is None or modified >= cutoff:
            out.append(task)
    return out
