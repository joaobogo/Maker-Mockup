"""Posting the queue to Microsoft Teams via a Power Automate webhook.

Microsoft's supported route for programmatic Teams messages is the Workflows
app with a "When a Teams webhook request is received" trigger; the URL it mints
accepts the message-with-attachments envelope built in
:mod:`taasflow_intent.delivery.adaptive_card`.

Standard library only, so the engine can run anywhere a scheduler can.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from taasflow_intent.config import EngineConfig
from taasflow_intent.delivery.adaptive_card import (
    build_card,
    build_empty_cycle_card,
    build_message,
)
from taasflow_intent.pipeline import CycleResult


class DeliveryError(RuntimeError):
    pass


@dataclass
class TeamsDelivery:
    """Sends cards to a Teams channel.  ``dry_run`` keeps everything local."""

    webhook_url: str = ""
    dry_run: bool = False
    timeout: int = 20
    max_attempts: int = 4
    #: Injected for tests; defaults to :func:`urllib.request.urlopen`.
    opener: Callable[..., Any] | None = None
    #: Payloads captured during a dry run, in send order.
    sent: list[dict[str, Any]] = field(default_factory=list)

    def _post(self, payload: dict[str, Any]) -> None:
        if self.dry_run or not self.webhook_url:
            self.sent.append(payload)
            return

        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.webhook_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = self.opener or urllib.request.urlopen
        delay = 2.0
        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                with opener(request, timeout=self.timeout) as response:
                    status = getattr(response, "status", 200)
                    if status >= 400:
                        raise DeliveryError(f"Teams webhook returned {status}")
                self.sent.append(payload)
                return
            except (urllib.error.URLError, TimeoutError, DeliveryError) as exc:
                last_error = exc
                if attempt == self.max_attempts:
                    break
                time.sleep(delay)
                delay *= 2
        raise DeliveryError(f"failed to post to Teams webhook: {last_error}")

    def send_cycle(
        self, result: CycleResult, config: EngineConfig, *, batch_size: int = 5
    ) -> int:
        """Post the cycle's delivered leads.  Returns the number of cards sent.

        Sending nothing is a valid outcome: when no account clears the bar the
        channel gets one honest "nothing qualified" card rather than filler.
        """
        if not result.delivered:
            self._post(
                build_message(
                    [build_empty_cycle_card(result.summary(), result.as_of.isoformat())],
                    summary="TaaSFlow Buyer Intent Queue — nothing qualified",
                )
            )
            return 0

        cards = []
        for scored in result.delivered:
            dossier = result.dossiers.get(scored.account.domain)
            if dossier is None:
                continue
            thresholds = config.thresholds_for(scored.account.segment)
            cards.append(
                build_card(
                    dossier,
                    thresholds=(thresholds.fit, thresholds.intent, thresholds.confidence),
                    requires_manual_review=result.requires_manual_review,
                )
            )

        # Teams renders a limited number of attachments per message cleanly, so
        # the queue goes out in small batches rather than one wall of cards.
        for start in range(0, len(cards), batch_size):
            batch = cards[start : start + batch_size]
            self._post(
                build_message(
                    batch,
                    summary=(
                        f"TaaSFlow Buyer Intent Queue — {len(cards)} accounts "
                        f"({result.as_of.isoformat()})"
                    ),
                )
            )
        return len(cards)
