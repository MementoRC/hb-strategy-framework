"""Tests for the market-data stream port, stream view, adapter and TapeStream fake (SF#121)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from data_type_primitives.common import TradeType
from data_type_primitives.tape import (
    BookDeltaRecord,
    BookSnapshotRecord,
    QuoteRecord,
    TapeGap,
    TradeRecord,
)

from strategy_framework.market_data import (
    MarketDataStreamView,
    StaleMarketDataError,
    StreamViewMarketData,
)
from strategy_framework.primitives.order_book import OrderBookEntry
from strategy_framework.protocols import MarketDataProtocol, MarketDataStreamProtocol
from strategy_framework.testing import MockClock, TapeStream

V = "binance"
P = "BTC-USDT"


def lv(price: str, qty: str) -> OrderBookEntry:
    return OrderBookEntry(price=Decimal(price), quantity=Decimal(qty))


def snap(
    seq: int, ts: int, bids: list[tuple[str, str]], asks: list[tuple[str, str]], pair: str = P
) -> BookSnapshotRecord:
    return BookSnapshotRecord(
        venue=V,
        trading_pair=pair,
        recv_ts_ns=ts,
        seq=seq,
        bids=tuple(lv(*b) for b in bids),
        asks=tuple(lv(*a) for a in asks),
    )


def delta(
    seq: int,
    ts: int,
    bids: list[tuple[str, str]] = (),
    asks: list[tuple[str, str]] = (),
    pair: str = P,  # type: ignore[assignment]
) -> BookDeltaRecord:
    return BookDeltaRecord(
        venue=V,
        trading_pair=pair,
        recv_ts_ns=ts,
        seq=seq,
        bids=tuple(lv(*b) for b in bids),
        asks=tuple(lv(*a) for a in asks),
    )


def quote(seq: int, ts: int, bid: str, bs: str, ask: str, a_s: str) -> QuoteRecord:
    return QuoteRecord(
        venue=V,
        trading_pair=P,
        recv_ts_ns=ts,
        seq=seq,
        bid_price=Decimal(bid),
        bid_size=Decimal(bs),
        ask_price=Decimal(ask),
        ask_size=Decimal(a_s),
    )


def gap(kind: str, ts: int, pair: str = P) -> TapeGap:
    return TapeGap(
        venue=V,
        trading_pair=pair,
        record_kind=kind,
        gap_kind="seq",
        expected=2,
        got=5,
        recv_ts_ns=ts,
    )


def base_snapshot(pair: str = P) -> BookSnapshotRecord:
    return snap(1, 100, [("99", "2"), ("98", "1")], [("101", "4"), ("102", "1")], pair)


class TestProtocolConformance:
    def test_tape_stream_satisfies_stream_protocol(self) -> None:
        assert isinstance(TapeStream([], MockClock()), MarketDataStreamProtocol)

    def test_adapter_satisfies_market_data_protocol(self) -> None:
        assert isinstance(StreamViewMarketData(MarketDataStreamView(), V), MarketDataProtocol)


class TestStreamView:
    def test_snapshot_gives_mid_and_book(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        assert view.mid(V, P) == Decimal(100)
        book = view.order_book_snapshot(V, P)
        assert [e.price for e in book.bids] == [Decimal(99), Decimal(98)]
        assert [e.price for e in book.asks] == [Decimal(101), Decimal(102)]

    def test_delta_sets_absolute_size(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        view.apply(delta(2, 200, bids=[("99", "7")], asks=[("100", "1")]))
        book = view.order_book_snapshot(V, P)
        assert book.bids[0].quantity == Decimal(7)
        assert book.asks[0].price == Decimal(100)
        assert view.mid(V, P) == Decimal("99.5")

    def test_delta_zero_deletes_level(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        view.apply(delta(2, 200, bids=[("99", "0")], asks=[("555", "0")]))
        book = view.order_book_snapshot(V, P)
        assert [e.price for e in book.bids] == [Decimal(98)]
        assert len(book.asks) == 2
        assert view.mid(V, P) == Decimal("99.5")

    def test_micro_price_leans_to_thin_side(self) -> None:
        view = MarketDataStreamView()
        view.apply(snap(1, 1, [("99", "3")], [("101", "1")]))
        assert view.micro_price(V, P) == Decimal("100.5")

    def test_book_gap_invalidates_until_next_snapshot(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        view.apply(gap("book_delta", 150))
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)
        with pytest.raises(StaleMarketDataError):
            view.order_book_snapshot(V, P)
        view.apply(delta(5, 160, bids=[("99", "1")]))  # ignored while invalid
        assert not view.is_book_valid(V, P)
        view.apply(snap(6, 170, [("10", "1")], [("12", "1")]))
        assert view.mid(V, P) == Decimal(11)

    def test_gap_is_isolated_per_key(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        view.apply(base_snapshot("ETH-USDT"))
        view.apply(gap("book_snapshot", 150, "ETH-USDT"))
        assert view.mid(V, P) == Decimal(100)
        with pytest.raises(StaleMarketDataError):
            view.mid(V, "ETH-USDT")

    def test_book_gap_does_not_fall_back_to_an_older_quote(self) -> None:
        view = MarketDataStreamView()
        view.apply(quote(1, 50, "1", "1", "3", "1"))
        view.apply(snap(2, 100, [("99", "1")], [("101", "1")]))
        view.apply(gap("book_delta", 150))
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)
        view.apply(quote(3, 120, "1", "1", "3", "1"))  # pre-gap quote arriving late
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)

    def test_delayed_book_gap_keeps_a_newer_quote(self) -> None:
        """R4: a gap older than the cached quote must not evict it."""
        view = MarketDataStreamView()
        view.apply(snap(1, 100, [("99", "1")], [("101", "1")]))
        view.apply(quote(2, 200, "10", "1", "12", "1"))
        view.apply(gap("book_delta", 150))
        assert view.mid(V, P) == Decimal(11)

    def test_quote_is_l1_source_when_no_book(self) -> None:
        view = MarketDataStreamView()
        view.apply(quote(1, 1, "10", "1", "12", "3"))
        assert view.mid(V, P) == Decimal(11)
        assert view.micro_price(V, P) == Decimal("10.5")
        view.apply(gap("quote", 2))
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)

    def test_trade_gap_does_not_invalidate_book(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())
        view.apply(gap("trade", 150))
        assert view.mid(V, P) == Decimal(100)

    def test_last_trade_tracked(self) -> None:
        view = MarketDataStreamView()
        trade = TradeRecord(
            venue=V,
            trading_pair=P,
            recv_ts_ns=1,
            seq=1,
            price=Decimal(5),
            size=Decimal(1),
            side=TradeType.BUY,
        )
        view.apply(trade)
        assert view.last_trade(V, P) == trade

    def test_no_data_raises(self) -> None:
        with pytest.raises(StaleMarketDataError):
            MarketDataStreamView().mid(V, P)

    async def test_adapter_serves_market_data_protocol(self) -> None:
        view = MarketDataStreamView()
        clock = MockClock()
        await view.consume(TapeStream([base_snapshot()], clock).book(P))
        adapter = StreamViewMarketData(view, V)
        assert adapter.get_mid_price(P) == Decimal(100)
        assert adapter.get_order_book_snapshot(P).best_bid == Decimal(99)
        with pytest.raises(NotImplementedError):
            await adapter.get_candles(P, "1m", 10)


class TestTapeStream:
    async def test_clock_set_once_per_record_before_yield(self) -> None:
        clock = MockClock()
        items = [base_snapshot(), delta(2, 100, bids=[("99", "1")]), delta(3, 250)]
        seen: list[tuple[str, int]] = []
        async for rec in TapeStream(items, clock).book(P):
            seen.append((rec.kind, clock.time_ns()))  # type: ignore[union-attr]
        assert seen == [("book_snapshot", 100), ("book_delta", 100), ("book_delta", 250)]

    async def test_gap_yielded_in_band_without_touching_clock(self) -> None:
        clock = MockClock()
        items: list[Any] = [base_snapshot(), gap("book_delta", 50), delta(5, 300)]
        out = [i async for i in TapeStream(items, clock).book(P)]
        assert isinstance(out[1], TapeGap)
        assert clock.time_ns() == 300

    async def test_filters_by_pair_and_kind(self) -> None:
        clock = MockClock()
        items: list[Any] = [base_snapshot(), quote(1, 120, "1", "1", "2", "1"), gap("trade", 130)]
        assert [i async for i in TapeStream(items, clock).trades(P)] == [items[2]]
        assert clock.time_ns() == 130  # only the gap (at 130) advanced the clock
        assert len([i async for i in TapeStream(items, clock).quotes(P)]) == 1
        assert [i async for i in TapeStream(items, clock).book("ETH-USDT")] == []


class TestReviewRegressions:
    def test_late_record_does_not_overwrite_newer_data(self) -> None:
        view = MarketDataStreamView()
        view.apply(quote(5, 500, "10", "1", "12", "1"))
        view.apply(quote(2, 200, "1", "1", "3", "1"))  # delayed
        assert view.mid(V, P) == Decimal(11)
        view.apply(snap(7, 700, [("20", "1")], [("22", "1")]))
        view.apply(snap(3, 300, [("1", "1")], [("3", "1")]))  # delayed
        view.apply(delta(4, 400, bids=[("20", "9")]))  # delayed
        assert view.mid(V, P) == Decimal(21)
        assert view.order_book_snapshot(V, P).bids[0].quantity == Decimal(1)

    def test_delayed_quote_older_than_a_book_gap_is_rejected(self) -> None:
        view = MarketDataStreamView()
        view.apply(base_snapshot())  # book at ts 100
        view.apply(gap("book_delta", 150))
        view.apply(quote(9, 75, "1", "1", "3", "1"))  # pre-gap quote arriving late
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)
        view.apply(quote(10, 200, "10", "1", "12", "1"))
        assert view.mid(V, P) == Decimal(11)

    async def test_invalidate_on_end_marks_keys_stale(self) -> None:
        view = MarketDataStreamView()
        await view.consume(TapeStream([base_snapshot()], MockClock()).book(P))
        assert view.mid(V, P) == Decimal(100)
        await view.consume(
            TapeStream([snap(2, 200, [("5", "1")], [("7", "1")])], MockClock()).book(P),
            invalidate_on_end=True,
        )
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)

    def test_empty_book_side_ignores_older_quote(self) -> None:
        view = MarketDataStreamView()
        view.apply(quote(1, 50, "1", "1", "3", "1"))
        view.apply(snap(2, 100, [("99", "1")], [("101", "1")]))
        view.apply(delta(3, 200, asks=[("101", "0")]))
        with pytest.raises(StaleMarketDataError):
            view.mid(V, P)

    def test_empty_book_side_uses_newer_quote(self) -> None:
        view = MarketDataStreamView()
        view.apply(snap(2, 100, [("99", "1")], [("101", "1")]))
        view.apply(delta(3, 200, asks=[("101", "0")]))
        view.apply(quote(4, 300, "10", "1", "12", "1"))
        assert view.mid(V, P) == Decimal(11)

    async def test_gap_advances_clock(self) -> None:
        clock = MockClock()
        items: list[Any] = [base_snapshot(), gap("book_delta", 400), delta(5, 400)]
        out = []
        async for i in TapeStream(items, clock).book(P):
            out.append((type(i).__name__, clock.time_ns()))
        assert out[1] == ("TapeGap", 400)

    async def test_interleaved_channels_do_not_abort(self) -> None:
        clock = MockClock()
        items: list[Any] = [
            base_snapshot(),
            quote(1, 300, "1", "1", "2", "1"),
            delta(2, 200, bids=[("99", "1")]),
        ]
        stream = TapeStream(items, clock)
        assert len([q async for q in stream.quotes(P)]) == 1
        assert len([b async for b in stream.book(P)]) == 2
        assert clock.time_ns() == 300


class TestContractValidated:
    """Fixtures built WITH validation: real tape invariants hold."""

    def test_validation_rejects_invalid_records(self) -> None:
        with pytest.raises(ValueError):
            QuoteRecord(
                venue=V,
                trading_pair=P,
                recv_ts_ns=1,
                seq=1,
                bid_price=1.5,
                bid_size=Decimal(1),
                ask_price=Decimal(2),
                ask_size=Decimal(1),  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError):
            snap(1, 1, [("98", "1"), ("99", "1")], [("101", "1")])  # bids not descending
        with pytest.raises(ValueError):
            snap(1, 1, [("99", "0")], [("101", "1")])  # quantity must be > 0

    async def test_replay_end_to_end_with_gap_recovery(self) -> None:
        clock = MockClock()
        items: list[Any] = [
            snap(1, 1_000, [("99.5", "1")], [("100.5", "1")]),
            delta(2, 2_000, bids=[("99.5", "0"), ("99.7", "2")]),
            gap("book_delta", 3_000),
            snap(5, 4_000, [("50", "1")], [("52", "1")]),
        ]
        view = MarketDataStreamView()
        mids: list[Decimal | None] = []
        async for item in TapeStream(items, clock).book(P):
            view.apply(item)
            try:
                mids.append(view.mid(V, P))
            except StaleMarketDataError:
                mids.append(None)
        assert mids == [Decimal(100), Decimal("100.1"), None, Decimal(51)]
        assert clock.time_ns() == 4_000
