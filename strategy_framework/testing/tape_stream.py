"""TapeStream: list-backed fake of MarketDataStreamProtocol that drives a MockClock."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from data_type_primitives.tape import TapeGap

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from data_type_primitives.tape import (
        BookDeltaRecord,
        BookSnapshotRecord,
        QuoteRecord,
        TradeRecord,
    )

    from strategy_framework.testing.clock import MockClock

_BOOK_KINDS = frozenset({"book_snapshot", "book_delta"})


class TapeStream:
    """Test double (not a reader): yields the given records and gaps, in list order.

    Before each record is yielded the clock is set to its ``recv_ts_ns`` (once per record).
    Gaps advance the clock to their ``recv_ts_ns``. The clock only moves forward.
    """

    def __init__(
        self,
        items: Sequence[QuoteRecord | BookSnapshotRecord | BookDeltaRecord | TradeRecord | TapeGap],
        clock: MockClock,
    ) -> None:
        self._items = list(items)
        self._clock = clock

    async def _emit(self, trading_pair: str, kinds: frozenset[str]) -> AsyncIterator[Any]:
        for item in self._items:
            if item.trading_pair != trading_pair:
                continue
            if isinstance(item, TapeGap):
                if item.record_kind in kinds:
                    self._advance(item.recv_ts_ns)
                    yield item
            elif item.kind in kinds:
                self._advance(item.recv_ts_ns)
                yield item

    def _advance(self, ts_ns: int) -> None:
        """Move the shared clock forward only (channels may interleave out of order)."""
        if ts_ns > self._clock.time_ns():
            self._clock.set_ns(ts_ns)

    def quotes(self, trading_pair: str) -> AsyncIterator[QuoteRecord | TapeGap]:
        return self._emit(trading_pair, frozenset({"quote"}))

    def book(
        self, trading_pair: str
    ) -> AsyncIterator[BookSnapshotRecord | BookDeltaRecord | TapeGap]:
        return self._emit(trading_pair, _BOOK_KINDS)

    def trades(self, trading_pair: str) -> AsyncIterator[TradeRecord | TapeGap]:
        return self._emit(trading_pair, frozenset({"trade"}))
