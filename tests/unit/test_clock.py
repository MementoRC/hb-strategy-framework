"""Strategy-wide injectable clock (#121 part 1)."""

from __future__ import annotations

import ast
import datetime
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
        # Bracket with wall reads; generous slack tolerates NTP steps/jitter.
        slack = 5 * NS
        before = time.time_ns()
        got = SystemClock().time_ns()
        after = time.time_ns()
        assert before - slack <= got <= after + slack

    def test_time_matches_time_ns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(time, "time_ns", lambda: 1_700_000_000_123_456_789)
        clock = SystemClock()
        assert clock.time_ns() == 1_700_000_000_123_456_789
        assert clock.time() == 1_700_000_000_123_456_789 / 1e9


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

    def test_runtime_type_hints_resolve(self) -> None:
        import typing

        hints = typing.get_type_hints(TripleBarrierExecutor.__init__)
        assert "clock" in hints
        assert typing.get_type_hints(TripleBarrierExecutor.tick)["now"] is datetime.datetime

    def test_tick_uses_caller_now_against_clock_based_start(self) -> None:
        """A wall-clock ``now`` against a mock-clock start is a mixed time base.

        Elapsed is measured from the executor-clock ``_started_at``; callers must pass
        ``utc_now(executor.clock)``. A real wall ``now`` here would be decades past the
        1970-based start and close immediately, so this pins the contract.
        """
        ex, market = make_tb_executor(time_limit_s=60)
        clock = MockClock(1_000 * NS)
        rebuilt = TripleBarrierExecutor(market=market, config=ex._config, clock=clock)
        rebuilt.start()
        started = rebuilt._started_at
        assert started is not None
        rebuilt.tick(started + datetime.timedelta(seconds=59))
        assert rebuilt.state == ExecutorState.ACTIVE
        rebuilt.tick(datetime.datetime.now(datetime.UTC))  # mismatched base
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


_WALL_CLOCK_CALLS = frozenset(
    {
        "time.time",
        "time.time_ns",
        "time.monotonic",
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
    }
)


def _wall_clock_calls(source: str) -> list[tuple[int, str]]:
    """Return (lineno, dotted name) of wall-clock calls, resolving import aliases."""
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                root_name = a.name.split(".")[0]
                aliases[a.asname or root_name] = a.name if a.asname else root_name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                aliases[a.asname or a.name] = f"{node.module}.{a.name}"
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        parts: list[str] = []
        func: ast.expr = node.func
        while isinstance(func, ast.Attribute):
            parts.append(func.attr)
            func = func.value
        if not isinstance(func, ast.Name):
            continue
        parts.append(aliases.get(func.id, func.id))
        dotted = ".".join(reversed(parts))
        if dotted in _WALL_CLOCK_CALLS:
            found.append((node.lineno, dotted))
    return found


class TestWallClockGuardDetector:
    @pytest.mark.parametrize(
        "src",
        [
            "import time\ntime.time()",
            "import time as t\nt.monotonic()",
            "from time import time\ntime()",
            "from time import time_ns as tn\ntn()",
            "import datetime\ndatetime.datetime.now()",
            "import datetime as dt\ndt.datetime.utcnow()",
            "from datetime import datetime\ndatetime.now()",
            "from datetime import datetime as D\nD.utcnow()",
        ],
    )
    def test_detects(self, src: str) -> None:
        assert len(_wall_clock_calls(src)) == 1

    def test_ignores_unrelated(self) -> None:
        assert not _wall_clock_calls("import time\ntime.sleep(1)\nx.time()")


def test_no_direct_wall_clock_reads() -> None:
    root = Path(strategy_framework.__file__).parent
    allowed = root / "protocols" / "clock.py"
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path == allowed:
            continue
        for lineno, name in _wall_clock_calls(path.read_text(encoding="utf-8")):
            offenders.append(f"{path.relative_to(root.parent)}:{lineno}: {name}()")
    assert not offenders, "direct wall-clock reads found:\n" + "\n".join(offenders)
