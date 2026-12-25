"""
circuit_breaker.py — Sliding-window circuit breaker.

Replaces the naive "N consecutive errors → kill switch" pattern with a
smarter rate-based approach:

  CLOSED  → normal operation
  OPEN    → requests blocked; waiting for recovery timeout
  HALF-OPEN → trial request allowed; success → CLOSED, failure → OPEN

States and transitions:
    CLOSED  --[error_rate > threshold]--> OPEN
    OPEN    --[cooldown expires]---------> HALF_OPEN
    HALF_OPEN --[success]--------------> CLOSED
    HALF_OPEN --[failure]--------------> OPEN (reset cooldown)

Sliding window:
    Tracks the last N requests (configurable window_size).
    Error rate = errors_in_window / window_size.
    This is more accurate than a rolling timer because it weights
    recent results; a single burst of errors doesn't permanently
    damage the score if the API recovers.

Thread-safety:
    Uses threading.Lock for state transitions.
    Safe to share across multiple scanner threads.
"""

import threading
import time
from collections import deque
from enum import Enum
from typing import Callable, Optional, TypeVar, Any

from core.logging.api_logger import get_logger, log_api_error
from utils.error_types import ApiError, RecoverableError, FatalError

log = get_logger("circuit_breaker")

T = TypeVar("T")


class CBState(Enum):
    CLOSED    = "CLOSED"       # normal, requests flow through
    OPEN      = "OPEN"         # blocking all requests
    HALF_OPEN = "HALF_OPEN"    # testing one request after cooldown


class CircuitBreakerOpenError(Exception):
    """Raised when a request is attempted while the circuit is OPEN."""
    def __init__(self, name: str, retry_at: float):
        self.retry_at = retry_at
        remaining = max(0, retry_at - time.time())
        super().__init__(
            f"Circuit breaker '{name}' is OPEN — "
            f"retry in {remaining:.0f}s"
        )


class CircuitBreaker:
    """
    Sliding-window circuit breaker.

    Parameters
    ----------
    name : str
        Human-readable name (used in logs, e.g. "bybit_private")
    window_size : int
        Number of recent requests tracked (default 20)
    error_threshold : float
        Error rate (0–1) that trips the breaker (default 0.40 = 40%)
    cooldown_sec : float
        Seconds to wait in OPEN state before trying HALF_OPEN (default 120)
    min_requests : int
        Minimum requests in window before the breaker can open (default 5)
        Prevents tripping on the very first few calls.
    """

    def __init__(
        self,
        name:            str,
        window_size:     int   = 20,
        error_threshold: float = 0.40,
        cooldown_sec:    float = 120.0,
        min_requests:    int   = 5,
    ) -> None:
        self.name            = name
        self.window_size     = window_size
        self.error_threshold = error_threshold
        self.cooldown_sec    = cooldown_sec
        self.min_requests    = min_requests

        self._state:     CBState          = CBState.CLOSED
        self._window:    deque[bool]      = deque(maxlen=window_size)  # True=success
        self._open_at:   float            = 0.0   # epoch when circuit opened
        self._lock:      threading.Lock   = threading.Lock()
        self._total:     int              = 0     # lifetime request count
        self._total_err: int              = 0     # lifetime error count

    # ══════════════════════════════════════════
    # PUBLIC INTERFACE
    # ══════════════════════════════════════════
    @property
    def state(self) -> CBState:
        with self._lock:
            return self._state

    @property
    def error_rate(self) -> float:
        """Fraction of errors in the current window (0.0 – 1.0)."""
        with self._lock:
            if not self._window:
                return 0.0
            failures = sum(1 for ok in self._window if not ok)
            return failures / len(self._window)

    def is_open(self) -> bool:
        """True if the circuit is blocking requests."""
        with self._lock:
            return self._state == CBState.OPEN and not self._should_attempt_reset()

    def call(
        self,
        fn:       Callable[..., T],
        *args:    Any,
        endpoint: str = "",
        **kwargs: Any,
    ) -> T:
        """
        Execute fn(*args, **kwargs) through the circuit breaker.

        - CLOSED / HALF_OPEN: executes the call, records result
        - OPEN: raises CircuitBreakerOpenError immediately

        Raises:
            CircuitBreakerOpenError if the circuit is OPEN
            Any exception raised by fn (after recording it as a failure)
        """
        with self._lock:
            if self._state == CBState.OPEN:
                if not self._should_attempt_reset():
                    raise CircuitBreakerOpenError(
                        self.name,
                        self._open_at + self.cooldown_sec,
                    )
                self._transition_to(CBState.HALF_OPEN)

        # Execute outside the lock so we don't block other threads
        try:
            result = fn(*args, **kwargs)
            self._record_success(endpoint)
            return result

        except FatalError:
            # Fatal errors (auth, invalid pair) are NOT circuit breaker events —
            # they indicate a misconfiguration, not transient API instability.
            # Record as failure for visibility but don't let them trip the breaker
            # (they would permanently open it even if the API is healthy).
            self._record_failure(endpoint, trip=False)
            raise

        except Exception as e:
            self._record_failure(endpoint, trip=True)
            raise

    # ══════════════════════════════════════════
    # MANUAL STATE CONTROL
    # ══════════════════════════════════════════
    def reset(self) -> None:
        """Manually close the circuit (e.g. operator intervention)."""
        with self._lock:
            self._window.clear()
            self._transition_to(CBState.CLOSED)
        log.info(f"[CB:{self.name}] Manually reset to CLOSED")

    def force_open(self) -> None:
        """Manually open the circuit (e.g. planned maintenance)."""
        with self._lock:
            self._transition_to(CBState.OPEN)
        log.warning(f"[CB:{self.name}] Manually forced OPEN")

    # ══════════════════════════════════════════
    # INTERNAL
    # ══════════════════════════════════════════
    def _record_success(self, endpoint: str = "") -> None:
        with self._lock:
            self._total += 1
            self._window.append(True)

            if self._state == CBState.HALF_OPEN:
                log.info(
                    f"[CB:{self.name}] HALF_OPEN trial SUCCESS "
                    f"→ transitioning to CLOSED | endpoint={endpoint}"
                )
                self._transition_to(CBState.CLOSED)

    def _record_failure(self, endpoint: str = "", trip: bool = True) -> None:
        with self._lock:
            self._total     += 1
            self._total_err += 1
            self._window.append(False)

            rate    = sum(1 for ok in self._window if not ok) / len(self._window)
            enough  = len(self._window) >= self.min_requests
            log.debug(
                f"[CB:{self.name}] failure recorded | "
                f"window_err_rate={rate*100:.1f}%  "
                f"window={len(self._window)}/{self.window_size}  "
                f"endpoint={endpoint}"
            )

            if self._state == CBState.HALF_OPEN:
                log.warning(
                    f"[CB:{self.name}] HALF_OPEN trial FAILED "
                    f"→ reopening circuit | endpoint={endpoint}"
                )
                self._transition_to(CBState.OPEN)
                return

            if trip and enough and rate >= self.error_threshold:
                if self._state == CBState.CLOSED:
                    log.error(
                        f"[CB:{self.name}] TRIPPED ✗ "
                        f"error_rate={rate*100:.1f}% ≥ {self.error_threshold*100:.0f}% | "
                        f"window={len(self._window)} requests | "
                        f"transitioning to OPEN for {self.cooldown_sec:.0f}s"
                    )
                    self._transition_to(CBState.OPEN)

    def _should_attempt_reset(self) -> bool:
        """Returns True if cooldown has elapsed (call inside lock)."""
        return (
            self._state == CBState.OPEN
            and time.time() >= self._open_at + self.cooldown_sec
        )

    def _transition_to(self, new_state: CBState) -> None:
        """State machine transition (call inside lock)."""
        old = self._state
        self._state = new_state

        if new_state == CBState.OPEN:
            self._open_at = time.time()
            self._window.clear()   # reset window so recovery starts clean

        if old != new_state:
            log.info(
                f"[CB:{self.name}] {old.value} → {new_state.value} | "
                f"total_requests={self._total}  total_errors={self._total_err}"
            )

    # ══════════════════════════════════════════
    # DIAGNOSTICS
    # ══════════════════════════════════════════
    def status(self) -> dict:
        with self._lock:
            win_len  = len(self._window)
            win_errs = sum(1 for ok in self._window if not ok)
            retry_at = self._open_at + self.cooldown_sec if self._state == CBState.OPEN else 0
            return {
                "name":          self.name,
                "state":         self._state.value,
                "error_rate":    f"{(win_errs / win_len * 100) if win_len else 0:.1f}%",
                "window":        f"{win_errs} errors / {win_len} requests",
                "threshold":     f"{self.error_threshold*100:.0f}%",
                "total":         self._total,
                "total_errors":  self._total_err,
                "retry_at":      retry_at,
                "retry_in_sec":  max(0, retry_at - time.time()) if retry_at else 0,
            }
