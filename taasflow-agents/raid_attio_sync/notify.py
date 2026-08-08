"""Run summary delivery. Files and stdout always work; Slack if configured."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path


def post_slack(webhook: str, text: str, timeout: int = 15) -> bool:
    payload = json.dumps({"text": text}).encode()
    req = urllib.request.Request(webhook, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, urllib.error.HTTPError):
        return False


def deliver(summary: str, cfg, run_id: str) -> list[str]:
    """Send the run summary everywhere configured. Returns what actually went out."""
    notify_cfg = cfg["notify"]
    delivered: list[str] = []

    for channel in notify_cfg.get("channels", []):
        if channel == "stdout":
            print(summary)
            delivered.append("stdout")

        elif channel == "file":
            path: Path = cfg.state_dir / f"summary-{run_id}.txt"
            path.write_text(summary)
            (cfg.state_dir / "summary-latest.txt").write_text(summary)
            delivered.append(f"file:{path}")

        elif channel == "slack":
            webhook = os.environ.get(notify_cfg.get("slack_webhook_env", ""), "")
            if not webhook:
                delivered.append("slack:skipped (no webhook in env)")
            elif post_slack(webhook, summary):
                delivered.append("slack")
            else:
                delivered.append("slack:failed")

    return delivered
