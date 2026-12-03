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
    Gaps are yielded as-is and leave the clock untouched.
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
                    yield item
            elif item.kind in kinds:
                self._clock.set_ns(item.recv_ts_ns)
                yield item

    def quotes(self, trading_pair: str) -> AsyncIterator[QuoteRecord | TapeGap]:
        return self._emit(trading_pair, frozenset({"quote"}))

    def book(
        self, trading_pair: str
    ) -> AsyncIterator[BookSnapshotRecord | BookDeltaRecord | TapeGap]:
        return self._emit(trading_pair, _BOOK_KINDS)

    def trades(self, trading_pair: str) -> AsyncIterator[TradeRecord | TapeGap]:
        return self._emit(trading_pair, frozenset({"trade"}))
