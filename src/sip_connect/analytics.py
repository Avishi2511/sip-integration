"""Product analytics events (funnel and per-step failure rates), emitted as structured logs.

Fields are limited to the ones the PRD lists; no keys, numbers or other personal data.
"""

from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("sip_connect.analytics")

EVENTS = frozenset(
    {
        "connect_viewed",
        "keys_checked",
        "connect_started",
        "step_finished",
        "connected",
        "test_call",
        "undo",
        "disconnect",
    }
)


def track(event: str, **fields: Any) -> None:
    if event not in EVENTS:
        raise ValueError(f"Unknown analytics event {event!r}")
    log.info(json.dumps({"event": event, **fields}, default=str, sort_keys=True))
