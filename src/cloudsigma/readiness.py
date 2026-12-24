"""Bounded polling of caller-defined, read-only resource observations.

This module does not infer provider status semantics. Supply a fetcher that
performs one read and predicates for readiness and (optionally) terminal state.
"""
from __future__ import annotations

import math
import time
from typing import Callable, Optional, TypeVar

T = TypeVar("T")


class ReadinessError(Exception):
    """Base error for bounded readiness polling."""


class ReadinessTimeout(ReadinessError):
    """The observation did not become ready within the configured bounds."""

    def __init__(self, attempts: int, timeout: float):
        self.attempts = attempts
        self.timeout = timeout
        super().__init__(
            "readiness not observed after {} read(s) within {:.3g}s".format(
                attempts, timeout
            )
        )


class TerminalStateError(ReadinessError):
    """A caller-designated terminal condition was observed."""

    def __init__(self, attempts: int):
        self.attempts = attempts
        super().__init__("terminal condition observed after {} read(s)".format(attempts))


def wait_until(
    fetch: Callable[[], T],
    ready: Callable[[T], bool],
    *,
    terminal: Optional[Callable[[T], bool]] = None,
    timeout: float = 60.0,
    interval: float = 1.0,
    max_attempts: int = 60,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Poll a read-only fetcher until ``ready`` or a strict bound is reached.

    The first read starts immediately; ``timeout`` bounds starting further reads.
    Even for a late reply, ``ready`` wins over ``terminal`` and a match
    takes precedence over the deadline.
    Configure the fetcher's connect/read timeout independently. ``max_attempts``
    also bounds calls, including when a test clock or scheduler does not advance.
    Fetcher and predicate exceptions propagate unchanged; writes are never retried
    or invoked by this function. Error messages intentionally omit observations.
    """
    for name, value in (("timeout", timeout), ("interval", interval)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("{} must be a finite number".format(name))
        if not math.isfinite(value) or value <= 0:
            raise ValueError("{} must be a finite positive number".format(name))
    if type(max_attempts) is not int or max_attempts <= 0:
        raise ValueError("max_attempts must be a positive integer")
    if not callable(fetch) or not callable(ready):
        raise TypeError("fetch and ready must be callable")
    if terminal is not None and not callable(terminal):
        raise TypeError("terminal must be callable")

    deadline = clock() + timeout
    attempts = 0
    while attempts < max_attempts:
        if attempts and clock() >= deadline:
            break
        observation = fetch()
        attempts += 1
        if ready(observation):
            return observation
        if terminal is not None and terminal(observation):
            raise TerminalStateError(attempts)
        remaining = deadline - clock()
        if remaining <= 0:
            break
        if attempts >= max_attempts:
            break
        sleep(min(float(interval), remaining))
    raise ReadinessTimeout(attempts, float(timeout))


__all__ = ["ReadinessError", "ReadinessTimeout", "TerminalStateError", "wait_until"]
