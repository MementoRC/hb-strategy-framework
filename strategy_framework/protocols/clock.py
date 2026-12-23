"""ClockProtocol: injectable time source for the whole framework.

Replay drivers supply a clock advanced to each record's ``recv_ts_ns`` (the dtp
tape uses the same epoch-nanosecond base), so strategy code never reads wall
time directly. Implementations satisfy the protocol structurally; the simulator
does not import strategy_framework.
"""

from __future__ import annotations

import datetime
import time
from typing import Protocol, runtime_checkable

_NS_PER_S = 1_000_000_000


@runtime_checkable
class ClockProtocol(Protocol):
    """Time source. ``time_ns`` is primary; ``time`` is its epoch-seconds view."""

    def time_ns(self) -> int:
        """Epoch nanoseconds."""
        ...

    def time(self) -> float:
        """Epoch seconds."""
        ...


class SystemClock:
    """Wall-clock implementation. The only place in the package allowed to read wall time."""

    def time_ns(self) -> int:
        return time.time_ns()

    def time(self) -> float:
        return time.time_ns() / 1e9


def utc_now(clock: ClockProtocol) -> datetime.datetime:
    """Return a tz-aware UTC datetime (microsecond precision) from ``clock``, using integer math."""
    ns = clock.time_ns()
    return datetime.datetime.fromtimestamp(ns // _NS_PER_S, datetime.UTC) + datetime.timedelta(
        microseconds=(ns % _NS_PER_S) // 1_000
    )
