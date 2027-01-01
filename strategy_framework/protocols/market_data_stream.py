"""Market-data stream port: push-style quotes, book and trades (SF#121 part 2).

Typed with the dtp tape records. Gaps are signalled in-band: a ``TapeGap`` is yielded
immediately before the record that revealed the gap. Live adapters and replay sources implement
this port structurally.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from data_type_primitives.tape import (
        BookDeltaRecord,
        BookSnapshotRecord,
        QuoteRecord,
        TapeGap,
        TradeRecord,
    )


@runtime_checkable
class MarketDataStreamProtocol(Protocol):
    """Push-style market data keyed by ``trading_pair`` (records carry the venue)."""

    def quotes(self, trading_pair: str) -> AsyncIterator[QuoteRecord | TapeGap]:
        """Stream L1 quotes (bid/ask price and size)."""
        ...

    def book(
        self, trading_pair: str
    ) -> AsyncIterator[BookSnapshotRecord | BookDeltaRecord | TapeGap]:
        """Stream book snapshots and deltas (a delta carries absolute sizes; 0 deletes)."""
        ...

    def trades(self, trading_pair: str) -> AsyncIterator[TradeRecord | TapeGap]:
        """Stream executed trades (aggressor side as ``TradeType``)."""
        ...
