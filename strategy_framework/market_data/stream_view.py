"""Stream-fed L1 / book view: the single mid source for stream-driven strategies (SF#121).

The view is keyed by ``(venue, trading_pair)``. It invalidates on ``TapeGap``: a book gap drops
the book until the next ``BookSnapshotRecord`` for that key; a quote gap drops the L1 quote until
the next quote. Queries on invalid state raise ``StaleMarketDataError``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from data_type_primitives.tape import (
    BookDeltaRecord,
    BookSnapshotRecord,
    QuoteRecord,
    TapeGap,
    TradeRecord,
    ns_to_ms,
)

from strategy_framework.primitives.order_book import OrderBookEntry, OrderBookSnapshot

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from decimal import Decimal

    from strategy_framework.primitives.candle import CandleData
    from strategy_framework.protocols.market_data import MarketDataProtocol

_Key = tuple[str, str]
_BOOK_KINDS = frozenset({"book_snapshot", "book_delta"})


class StaleMarketDataError(LookupError):
    """No valid market data: nothing received yet, or invalidated by a gap."""


@dataclass
class _Book:
    bids: dict[Decimal, Decimal] = field(default_factory=dict)
    asks: dict[Decimal, Decimal] = field(default_factory=dict)
    ts_ns: int = 0

    def best_bid(self) -> tuple[Decimal, Decimal] | None:
        return (p, self.bids[p]) if (p := max(self.bids, default=None)) is not None else None

    def best_ask(self) -> tuple[Decimal, Decimal] | None:
        return (p, self.asks[p]) if (p := min(self.asks, default=None)) is not None else None


def _apply_levels(side: dict[Decimal, Decimal], levels: tuple[OrderBookEntry, ...]) -> None:
    for level in levels:
        if level.quantity == 0:
            side.pop(level.price, None)
        else:
            side[level.price] = level.quantity


class MarketDataStreamView:
    """Keeps L1 and book state from stream records; provides mid and micro-price."""

    def __init__(self) -> None:
        self._books: dict[_Key, _Book] = {}
        self._quotes: dict[_Key, QuoteRecord] = {}
        self._last_trades: dict[_Key, TradeRecord] = {}
        self._high_water: dict[tuple[_Key, str], tuple[int, int]] = {}
        self._quote_floor: dict[_Key, int] = {}  # quotes older than a gap / the book are stale

    def _is_late(self, key: _Key, record: object) -> bool:
        """True if an older (recv_ts_ns, seq) than one already applied for this key/channel."""
        kind = getattr(record, "kind", "")
        channel = "book" if kind in _BOOK_KINDS else kind
        order = (getattr(record, "recv_ts_ns", 0), getattr(record, "seq", 0))
        last = self._high_water.get((key, channel))
        if last is not None and order < last:
            return True
        self._high_water[(key, channel)] = order
        return False

    def apply(
        self, record: QuoteRecord | BookSnapshotRecord | BookDeltaRecord | TradeRecord | TapeGap
    ) -> None:
        """Apply one stream item; records older than the last applied one are dropped."""
        if isinstance(record, TapeGap):
            self._on_gap(record)
            return
        key = (record.venue, record.trading_pair)
        if isinstance(record, QuoteRecord) and record.recv_ts_ns < self._quote_floor.get(key, 0):
            return  # a pre-gap quote arriving late must not revive the invalidated L1
        if self._is_late(key, record):
            return
        if isinstance(record, BookSnapshotRecord):
            book = _Book(ts_ns=record.recv_ts_ns)
            _apply_levels(book.bids, record.bids)
            _apply_levels(book.asks, record.asks)
            self._books[key] = book
        elif isinstance(record, BookDeltaRecord):
            delta_book = self._books.get(key)
            if delta_book is None:  # invalid until the next snapshot
                return
            _apply_levels(delta_book.bids, record.bids)
            _apply_levels(delta_book.asks, record.asks)
            delta_book.ts_ns = record.recv_ts_ns
        elif isinstance(record, QuoteRecord):
            self._quotes[key] = record
        else:
            self._last_trades[key] = record

    async def consume(
        self,
        stream: AsyncIterator[
            QuoteRecord | BookSnapshotRecord | BookDeltaRecord | TradeRecord | TapeGap
        ],
        *,
        invalidate_on_end: bool = False,
    ) -> None:
        """Apply every item of ``stream`` until it ends.

        With ``invalidate_on_end`` every key seen on this stream is marked stale when it ends
        (or fails), so a dead feed cannot leave frozen prices behind.
        """
        seen: set[_Key] = set()
        try:
            async for item in stream:
                seen.add((item.venue, item.trading_pair))
                self.apply(item)
        finally:
            if invalidate_on_end:
                for venue, pair in seen:
                    self.invalidate(venue, pair)

    def invalidate(self, venue: str, trading_pair: str) -> None:
        """Mark the book and L1 quote of a key stale until fresh data arrives."""
        key = (venue, trading_pair)
        self._books.pop(key, None)
        self._quotes.pop(key, None)

    def _on_gap(self, gap: TapeGap) -> None:
        key = (gap.venue, gap.trading_pair)
        if gap.record_kind in _BOOK_KINDS:
            book = self._books.pop(key, None)
            book_ts = book.ts_ns if book is not None else 0
            self._raise_quote_floor(key, max(gap.recv_ts_ns, book_ts))
        elif gap.record_kind == "quote":
            self._quotes.pop(key, None)
            self._quote_floor[key] = max(self._quote_floor.get(key, 0), gap.recv_ts_ns)

    def _raise_quote_floor(self, key: _Key, floor: int) -> None:
        """Quotes below the floor are stale (else mid falls back to them); newer ones stay."""
        floor = max(self._quote_floor.get(key, 0), floor)
        self._quote_floor[key] = floor
        quote = self._quotes.get(key)
        if quote is not None and quote.recv_ts_ns < floor:
            del self._quotes[key]

    def is_book_valid(self, venue: str, trading_pair: str) -> bool:
        return (venue, trading_pair) in self._books

    def last_trade(self, venue: str, trading_pair: str) -> TradeRecord | None:
        return self._last_trades.get((venue, trading_pair))

    def _top(self, venue: str, trading_pair: str) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Best (bid price, bid size, ask price, ask size) from the book, else the L1 quote."""
        key = (venue, trading_pair)
        book = self._books.get(key)
        if book is not None:
            bid, ask = book.best_bid(), book.best_ask()
            if bid is not None and ask is not None:
                return bid[0], bid[1], ask[0], ask[1]
        quote = self._quotes.get(key)
        if quote is not None and book is not None and quote.recv_ts_ns < book.ts_ns:
            quote = None  # the book is newer: an older cached quote would be stale
        if quote is not None and quote.bid_size > 0 and quote.ask_size > 0:
            return quote.bid_price, quote.bid_size, quote.ask_price, quote.ask_size
        raise StaleMarketDataError(f"no valid top of book for {venue}/{trading_pair}")

    def mid(self, venue: str, trading_pair: str) -> Decimal:
        bid, _, ask, _ = self._top(venue, trading_pair)
        return (bid + ask) / 2

    def micro_price(self, venue: str, trading_pair: str) -> Decimal:
        """Size-weighted mid: leans toward the side with less resting size."""
        bid, bid_size, ask, ask_size = self._top(venue, trading_pair)
        return (bid * ask_size + ask * bid_size) / (bid_size + ask_size)

    def order_book_snapshot(self, venue: str, trading_pair: str) -> OrderBookSnapshot:
        book = self._books.get((venue, trading_pair))
        if book is None:
            raise StaleMarketDataError(f"no valid book for {venue}/{trading_pair}")
        return OrderBookSnapshot(
            timestamp=ns_to_ms(book.ts_ns),
            bids=[
                OrderBookEntry(price=p, quantity=book.bids[p])
                for p in sorted(book.bids, reverse=True)
            ],
            asks=[OrderBookEntry(price=p, quantity=book.asks[p]) for p in sorted(book.asks)],
        )


class StreamViewMarketData:
    """Serves ``MarketDataProtocol`` from a stream view for one venue (additive adapter).

    Candles are not part of the stream; they are delegated to ``candles_source`` when given.
    """

    def __init__(
        self,
        view: MarketDataStreamView,
        venue: str,
        candles_source: MarketDataProtocol | None = None,
    ) -> None:
        self._view = view
        self._venue = venue
        self._candles_source = candles_source

    def get_mid_price(self, trading_pair: str) -> Decimal:
        return self._view.mid(self._venue, trading_pair)

    def get_order_book_snapshot(self, trading_pair: str) -> OrderBookSnapshot:
        return self._view.order_book_snapshot(self._venue, trading_pair)

    async def get_candles(self, trading_pair: str, interval: str, limit: int) -> list[CandleData]:
        if self._candles_source is None:
            raise NotImplementedError("no candles_source configured for StreamViewMarketData")
        return await self._candles_source.get_candles(trading_pair, interval, limit)
