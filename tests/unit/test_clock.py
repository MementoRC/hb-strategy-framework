"""Strategy-wide injectable clock (#121 part 1)."""

from __future__ import annotations

import datetime
import re
import time
from decimal import Decimal
from pathlib import Path

import pytest

import strategy_framework
from strategy_framework.executors.base import ExecutorState
from strategy_framework.executors.triple_barrier import TripleBarrierExecutor
from strategy_framework.linked_orders.config import LinkedOrderManagerConfig
from strategy_framework.linked_orders.manager import EmulatedLinkedOrderManager
from strategy_framework.linked_orders.protocols import ClockProtocol as LinkedClockProtocol
from strategy_framework.protocols import ClockProtocol, SystemClock, utc_now
from strategy_framework.testing import MockClock
from strategy_framework.testing.fake_linked_venue import FakeEmulationVenue, StringLinkIdCodec
from tests.unit.executors.test_triple_barrier import make_tb_executor

NS = 1_000_000_000


class TestSystemClock:
    def test_satisfies_protocol(self) -> None:
        assert isinstance(SystemClock(), ClockProtocol)

    def test_is_roughly_wall_time(self) -> None:
        before = time.time_ns()
        got = SystemClock().time_ns()
        after = time.time_ns()
        assert before <= got <= after

    def test_time_matches_time_ns(self) -> None:
        clock = SystemClock()
        assert abs(clock.time() - clock.time_ns() / 1e9) < 1.0


class TestMockClock:
    def test_satisfies_both_protocols(self) -> None:
        clock = MockClock()
        assert isinstance(clock, ClockProtocol)
        assert isinstance(clock, LinkedClockProtocol)

    def test_start_and_time(self) -> None:
        clock = MockClock(start_ns=1_500_000_000)
        assert clock.time_ns() == 1_500_000_000
        assert clock.time() == 1.5

    def test_set_and_advance(self) -> None:
        clock = MockClock()
        clock.set_ns(10)
        clock.advance_ns(5)
        assert clock.time_ns() == 15
        clock.advance(2)
        assert clock.time_ns() == 15 + 2 * NS
        clock.advance(Decimal("0.5"))
        assert clock.time_ns() == 15 + 2 * NS + NS // 2

    def test_set_same_value_allowed(self) -> None:
        clock = MockClock(7)
        clock.set_ns(7)
        assert clock.time_ns() == 7

    def test_going_backwards_raises(self) -> None:
        clock = MockClock(100)
        with pytest.raises(ValueError, match="backwards"):
            clock.set_ns(99)
        with pytest.raises(ValueError, match="backwards"):
            clock.advance_ns(-1)
        with pytest.raises(ValueError, match="backwards"):
            clock.advance(-0.1)
        assert clock.time_ns() == 100


class TestUtcNow:
    def test_exact_microsecond_conversion(self) -> None:
        got = utc_now(MockClock(1_700_000_000_123_456_789))
        assert got == datetime.datetime(2023, 11, 14, 22, 13, 20, 123456, tzinfo=datetime.UTC)
        assert got.tzinfo is datetime.UTC

    def test_epoch(self) -> None:
        assert utc_now(MockClock(0)) == datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)


class TestExecutorClock:
    def test_default_clock_is_system_clock(self) -> None:
        ex, _ = make_tb_executor()
        assert isinstance(ex.clock, SystemClock)
        ex.start()
        assert ex._started_at is not None
        assert abs((datetime.datetime.now(datetime.UTC) - ex._started_at).total_seconds()) < 5

    def test_injected_clock_drives_started_at_and_time_limit(self) -> None:
        ex, market = make_tb_executor(time_limit_s=60)
        clock = MockClock(1_700_000_000 * NS)
        rebuilt = TripleBarrierExecutor(market=market, config=ex._config, clock=clock)
        assert rebuilt.clock is clock
        rebuilt.start()
        assert rebuilt.state == ExecutorState.ACTIVE
        assert rebuilt._started_at == utc_now(clock)
        clock.advance(30)
        assert rebuilt.elapsed_seconds == 30.0
        rebuilt.tick(utc_now(clock))
        assert rebuilt.state == ExecutorState.ACTIVE
        clock.advance(31)
        assert rebuilt.elapsed_seconds == 61.0
        rebuilt.tick(utc_now(clock))
        assert rebuilt.state == ExecutorState.CLOSED


class TestLinkedManagerClock:
    @staticmethod
    def _build(clock: object | None = None) -> EmulatedLinkedOrderManager:
        return EmulatedLinkedOrderManager(
            FakeEmulationVenue(),
            StringLinkIdCodec(),
            LinkedOrderManagerConfig(
                enabled=True, allow_volatile_store=True, allow_volatile_group_ids=True
            ),
            clock=clock,  # type: ignore[arg-type]
        )

    def test_accepts_time_only_clock(self) -> None:
        class TimeOnly:
            def time(self) -> float:
                return 42.0

        clock = TimeOnly()
        assert self._build(clock)._clock is clock

    def test_defaults_to_system_clock(self) -> None:
        assert isinstance(self._build()._clock, SystemClock)


_WALL_CLOCK_PATTERNS = [
    r"time\.time\(",
    r"time\.time_ns\(",
    r"time\.monotonic\(",
    r"datetime\.(datetime\.)?now\(",
    r"datetime\.(datetime\.)?utcnow\(",
]


def test_no_direct_wall_clock_reads() -> None:
    root = Path(strategy_framework.__file__).parent
    allowed = root / "protocols" / "clock.py"
    regexes = [re.compile(p) for p in _WALL_CLOCK_PATTERNS]
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path == allowed:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(rx.search(line) for rx in regexes):
                offenders.append(f"{path.relative_to(root.parent)}:{lineno}: {line.strip()}")
    assert not offenders, "direct wall-clock reads found:\n" + "\n".join(offenders)
