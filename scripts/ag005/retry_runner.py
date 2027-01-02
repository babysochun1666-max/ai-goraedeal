#!/usr/bin/env python3
"""Bounded retry, error classification, and fail-safe circuit breaker for AG-005."""

from __future__ import annotations

import json
import random
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
NON_RETRYABLE_HTTP_STATUSES = frozenset({400, 401, 403, 404, 422})


class RetryableError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class NonRetryableError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class CircuitOpenError(RuntimeError):
    pass


def classify_http_status(status_code: int) -> str:
    if status_code in RETRYABLE_HTTP_STATUSES:
        return "retryable"
    if status_code in NON_RETRYABLE_HTTP_STATUSES:
        return "non_retryable"
    return "non_retryable" if 400 <= status_code < 500 else "retryable" if status_code >= 500 else "ok"


@dataclass
class RetryRecord:
    succeeded: bool
    attempts: int
    delays_seconds: list[float] = field(default_factory=list)
    final_error: str = ""
    halted_by_circuit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CircuitBreaker:
    """Minimal file-backed or in-memory circuit breaker to halt on repeated failures."""

    def __init__(self, *, threshold: int = 3, state_path: Optional[Path] = None):
        self.threshold = max(1, threshold)
        self.state_path = state_path
        self.consecutive_failures = 0
        self.state = "CLOSED"
        if state_path and state_path.exists():
            self._load()

    def _load(self) -> None:
        if not self.state_path:
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.consecutive_failures = int(data.get("consecutive_failures", 0))
            self.state = str(data.get("state", "CLOSED"))
        except (OSError, ValueError, TypeError):
            # Fail closed into OPEN if persisted breaker state is corrupted
            self.state = "OPEN"

    def _save(self) -> None:
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(
                {"state": self.state, "consecutive_failures": self.consecutive_failures},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def ensure_closed(self) -> None:
        if self.state != "CLOSED":
            raise CircuitOpenError(
                f"circuit_open:consecutive_failures={self.consecutive_failures}"
            )

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.state = "CLOSED"
        self._save()

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.threshold:
            self.state = "OPEN"
        self._save()


def run_with_retry(
    fn: Callable[[], T],
    *,
    max_retries: int = 2,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    jitter: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
    breaker: Optional[CircuitBreaker] = None,
) -> tuple[Optional[T], RetryRecord]:
    if breaker is not None:
        try:
            breaker.ensure_closed()
        except CircuitOpenError as exc:
            return None, RetryRecord(
                succeeded=False,
                attempts=0,
                final_error=str(exc),
                halted_by_circuit=True,
            )

    delays: list[float] = []
    attempts = 0
    last_error = ""

    for attempt in range(max_retries + 1):
        attempts += 1
        try:
            value = fn()
            if breaker is not None:
                breaker.record_success()
            return value, RetryRecord(
                succeeded=True, attempts=attempts, delays_seconds=delays
            )
        except NonRetryableError as exc:
            last_error = f"non_retryable:{exc}"
            if breaker is not None:
                breaker.record_failure()
            return None, RetryRecord(
                succeeded=False,
                attempts=attempts,
                delays_seconds=delays,
                final_error=last_error,
                halted_by_circuit=(breaker is not None and breaker.state == "OPEN"),
            )
        except (RetryableError, TimeoutError, ConnectionError) as exc:
            last_error = f"retryable:{exc}"
            if attempt >= max_retries:
                if breaker is not None:
                    breaker.record_failure()
                return None, RetryRecord(
                    succeeded=False,
                    attempts=attempts,
                    delays_seconds=delays,
                    final_error=last_error,
                    halted_by_circuit=(breaker is not None and breaker.state == "OPEN"),
                )
            retry_after = getattr(exc, "retry_after", None)
            if isinstance(retry_after, (int, float)) and retry_after > 0:
                delay = min(float(retry_after), max_delay)
            else:
                delay = min(base_delay * (2 ** attempt), max_delay)
                if jitter:
                    delay = min(delay * random.uniform(0.8, 1.2), max_delay)
            delays.append(round(delay, 3))
            sleep_fn(delay)
        except Exception as exc:
            # Unknown exceptions fail closed without retrying to prevent runaway loops
            last_error = f"fatal:{type(exc).__name__}:{exc}"
            if breaker is not None:
                breaker.record_failure()
            return None, RetryRecord(
                succeeded=False,
                attempts=attempts,
                delays_seconds=delays,
                final_error=last_error,
                halted_by_circuit=(breaker is not None and breaker.state == "OPEN"),
            )

    return None, RetryRecord(succeeded=False, attempts=attempts, delays_seconds=delays, final_error=last_error)
