"""Per-endpoint numbers read back from lane I's metrics store (wave 2, lane P).

`ApiPlatformMiddleware` writes one `use_case` event per request, named by the route template
(`GET /api/securities/{ref}`). This module turns those events into one `EndpointStats` per endpoint:

- latency p50, p95 and p99 in milliseconds (the same nearest-rank maths as the Health view);
- requests per minute over the window, and the busiest single minute;
- the failure rate: 5xx and unhandled errors over ALL requests. 4xx answers (a bad token, a
  missing record, a 422) are counted on their own as `client_errors`, never as failures.

Names, groups and amounts cannot appear here: the only text is the route template.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from loan_manager.application.agent.metrics import Percentiles, percentiles
from loan_manager.application.interfaces.metrics import (
    KIND_USE_CASE,
    OUTCOME_ERROR,
    OUTCOME_REFUSED,
    MetricEvent,
)

DEFAULT_WINDOW = timedelta(minutes=5)
_FOUR_DP = Decimal("0.0001")
_ENDPOINT_NAME = re.compile(r"^((GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|OTHER) /|<unmatched>$)")


@dataclass(frozen=True)
class EndpointStats:
    endpoint: str
    requests: int
    client_errors: int  # 4xx
    server_errors: int  # 5xx and unhandled
    failure_rate: Decimal  # server_errors / requests
    latency: Percentiles  # p50, p95, p99 in ms
    requests_per_minute: Decimal  # requests / window minutes
    peak_per_minute: int  # the busiest whole minute


def is_endpoint_event(event: MetricEvent) -> bool:
    return event.kind == KIND_USE_CASE and bool(_ENDPOINT_NAME.match(event.name))


def endpoint_stats(
    events: Sequence[MetricEvent],
    *,
    now: datetime,
    window: timedelta = DEFAULT_WINDOW,
) -> tuple[EndpointStats, ...]:
    """`events` and `now` are UTC and naive, as the store keeps them. Only events inside
    `window` count. Sorted by endpoint name."""
    since = now - window
    by_endpoint: dict[str, list[MetricEvent]] = {}
    for event in events:
        if is_endpoint_event(event) and since <= event.at <= now:
            by_endpoint.setdefault(event.name, []).append(event)
    minutes = Decimal(window.total_seconds()) / Decimal(60)
    stats = []
    for name in sorted(by_endpoint):
        rows = by_endpoint[name]
        server = sum(1 for e in rows if e.outcome == OUTCOME_ERROR)
        client = sum(1 for e in rows if e.outcome == OUTCOME_REFUSED)
        latency = percentiles([float(e.duration_ms) for e in rows])
        assert latency is not None  # rows is never empty
        per_minute = Counter(e.at.replace(second=0, microsecond=0) for e in rows)
        stats.append(
            EndpointStats(
                endpoint=name,
                requests=len(rows),
                client_errors=client,
                server_errors=server,
                failure_rate=(Decimal(server) / Decimal(len(rows))).quantize(
                    _FOUR_DP, rounding=ROUND_HALF_UP
                ),
                latency=latency,
                requests_per_minute=(Decimal(len(rows)) / minutes).quantize(
                    _FOUR_DP, rounding=ROUND_HALF_UP
                ),
                peak_per_minute=max(per_minute.values()),
            )
        )
    return tuple(stats)
