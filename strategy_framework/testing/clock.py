"""MockClock: manually advanced clock for tests and replay."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

_NS_PER_S = Decimal(1_000_000_000)


class MockClock:
    """Monotonic, manually driven clock satisfying both clock protocols."""

    def __init__(self, start_ns: int = 0) -> None:
        self._ns = start_ns

    def time_ns(self) -> int:
        return self._ns

    def time(self) -> float:
        return self._ns / 1e9

    def set_ns(self, ns: int) -> None:
        if ns < self._ns:
            raise ValueError(f"clock cannot go backwards: {ns} < {self._ns}")
        self._ns = ns

    def advance_ns(self, delta: int) -> None:
        if delta < 0:
            raise ValueError(f"clock cannot go backwards: delta={delta}")
        self._ns += delta

    def advance(self, seconds: float | Decimal) -> None:
        """Advance by seconds, rounded to the nearest nanosecond via Decimal."""
        delta = int((Decimal(str(seconds)) * _NS_PER_S).to_integral_value(ROUND_HALF_EVEN))
        self.advance_ns(delta)
