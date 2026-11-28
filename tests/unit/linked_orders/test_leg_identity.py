"""Tests: the manager keys recover, lost-reply adoption and orphan cancel on the link tag (#110).

IB-like venue: snapshots report a numeric broker id as `client_order_id`; `link_tag` and fills
carry the tag. Kraken-like venue: the venue cid is the tag.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from strategy_framework.linked_orders import manager as manager_module
from strategy_framework.linked_orders.config import LinkedOrderManagerConfig
from strategy_framework.linked_orders.events import LinkedEventKind as K
from strategy_framework.linked_orders.manager import EmulatedLinkedOrderManager
from strategy_framework.linked_orders.types import DegradedReason as R
from strategy_framework.linked_orders.types import GroupState as S
from strategy_framework.linked_orders.types import LegFill, LegSnapshot, LegStatus
from strategy_framework.testing.fake_linked_venue import FakeEmulationVenue, Int32LinkIdCodec
from tests.unit.linked_orders.builders import oco_spec
from tests.unit.linked_orders.manager_helpers import (
    CONFIG,
    TARGET,
    SpyStore,
    events,
    leg,
    record,
    spawn,
    spin,
)

if TYPE_CHECKING:
    from strategy_framework.linked_orders.protocols import LinkedOrderIdCodec
    from strategy_framework.testing.fake_linked_venue import (
        ManualClock,
        RecordingEmitter,
        StringLinkIdCodec,
    )

D = Decimal
MANAGER_LOGGER = "strategy_framework.linked_orders.manager"
DISAGREES = "venue client_order_id disagrees with link tag"
TAG0, TAG1 = "hbl-1-0", "hbl-1-1"


@pytest.fixture
def ib_venue() -> FakeEmulationVenue:
    return FakeEmulationVenue(numeric_snapshot_cids=True)


@pytest.fixture
def kraken_venue() -> FakeEmulationVenue:
    return FakeEmulationVenue(tag_cids=True)


@pytest.fixture
def store(ib_venue: FakeEmulationVenue) -> SpyStore:
    return SpyStore(ib_venue.call_log)


def build(
    venue: FakeEmulationVenue,
    codec: LinkedOrderIdCodec,
    clock: ManualClock,
    store: SpyStore,
    emitter: RecordingEmitter | None = None,
    config: LinkedOrderManagerConfig = CONFIG,
) -> EmulatedLinkedOrderManager:
    return EmulatedLinkedOrderManager(venue, codec, config, store=store, clock=clock, bus=emitter)


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == MANAGER_LOGGER
        and r.levelno == logging.WARNING
        and not r.getMessage().startswith("group ids,")  # unrelated volatile-id construction note
    ]


def tag_fill(tag: str, cumulative: int, fill_id: str = "f1") -> LegFill:
    return LegFill(tag, D(cumulative), D(100), 0.0, fill_id)


async def test_ib_like_snapshots_report_numeric_cids_but_carry_the_tag(
    ib_venue: FakeEmulationVenue, codec: StringLinkIdCodec, clock: ManualClock, store: SpyStore
) -> None:
    manager = build(ib_venue, codec, clock, store)
    await manager.place_oco(TARGET, oco_spec())
    snap = (await ib_venue.list_open_legs(TARGET))[0]
    assert snap.link_tag == TAG0
    assert snap.client_order_id.isdigit()
    assert leg(manager, 0).client_order_id == TAG0


async def test_recover_matches_stored_legs_on_the_tag_not_the_numeric_cid(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
    emitter: RecordingEmitter,
) -> None:
    await build(ib_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    fresh = build(ib_venue, codec, clock, store, emitter)
    await fresh.recover([TARGET])
    assert fresh.get_handle("1").state is S.ARMED
    assert R.LINK_BROKEN not in record(fresh).degraded_reasons
    assert events(emitter, K.DEGRADED) == []
    assert events(emitter, K.ORPHAN_FOUND) == []


async def test_recover_with_a_different_tag_at_the_index_is_still_link_broken(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
    emitter: RecordingEmitter,
) -> None:
    await build(ib_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    stored = store.load_all()[0]
    legs = (replace(stored.legs[0], link_tag="hbl-9-0"), stored.legs[1])
    store.save(replace(stored, legs=legs))
    fresh = build(ib_venue, codec, clock, store, emitter)
    await fresh.recover([TARGET])
    assert R.LINK_BROKEN in record(fresh).degraded_reasons


async def test_recover_compares_int_and_str_forms_of_a_tag_as_equal(
    clock: ManualClock, emitter: RecordingEmitter
) -> None:
    venue = FakeEmulationVenue(tag_cids=True)
    int_codec = Int32LinkIdCodec()
    store = SpyStore(venue.call_log)
    await build(venue, int_codec, clock, store).place_oco(TARGET, oco_spec())
    stored = store.load_all()[0]
    assert isinstance(stored.legs[0].link_tag, int)
    # the stored tag is the str form while the venue still reports ints
    legs = tuple(replace(lg, link_tag=str(lg.link_tag)) for lg in stored.legs)
    store.save(replace(stored, legs=legs))
    fresh = build(venue, int_codec, clock, store, emitter)
    await fresh.recover([TARGET])
    assert R.LINK_BROKEN not in record(fresh).degraded_reasons


async def test_lost_reply_resolves_to_the_tag_and_warns_once(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = build(ib_venue, codec, clock, store)
    ib_venue.script_place("unknown")
    await manager.place_oco(TARGET, oco_spec())
    assert leg(manager, 0).client_order_id is None
    caplog.set_level(logging.WARNING, logger=MANAGER_LOGGER)
    clock.advance(1.0)
    await manager.tick()
    assert leg(manager, 0).client_order_id == TAG0
    assert leg(manager, 0).status is LegStatus.OPEN
    found = [w for w in warnings_of(caplog) if DISAGREES in w]
    assert len(found) == 1
    assert TARGET in found[0]
    assert TAG0 in found[0]
    assert ib_venue.snapshot(TAG0).client_order_id in found[0]
    clock.advance(5.0)
    await manager.tick()
    assert len([w for w in warnings_of(caplog) if DISAGREES in w]) == 1
    # a later fill carrying the tag is applied
    await manager.on_fill(tag_fill(TAG0, 1))
    assert leg(manager, 0).filled == D(1)
    assert record(manager).state in (S.TRIGGERED, S.COMPLETED)


async def test_fill_buffered_under_the_tag_is_replayed_after_lost_reply_resolution(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
) -> None:
    manager = build(ib_venue, codec, clock, store)
    ib_venue.script_place("unknown")
    await manager.place_oco(TARGET, oco_spec())
    await manager.on_fill(tag_fill(TAG0, 1))  # the venue snapshot below still says filled=0
    assert leg(manager, 0).filled == 0
    assert len(manager._buffer) == 1  # noqa: SLF001
    clock.advance(1.0)
    await manager.tick()
    assert leg(manager, 0).client_order_id == TAG0
    assert leg(manager, 0).filled == D(1)
    assert len(manager._buffer) == 0  # noqa: SLF001
    assert manager._by_cid[TAG0] == 1  # noqa: SLF001


async def test_orphan_on_ib_like_venue_cancels_by_tag_and_reports_both_ids(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
    emitter: RecordingEmitter,
) -> None:
    await build(ib_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    config = LinkedOrderManagerConfig(enabled=True, cancel_orphans=True)
    fresh = build(ib_venue, codec, clock, SpyStore(), emitter, config)
    await fresh.recover([TARGET])
    assert sorted(c[2] for c in ib_venue.calls("cancel_leg")) == [TAG0, TAG1]
    orphans = sorted(events(emitter, K.ORPHAN_FOUND), key=lambda e: e.leg_index or 0)
    assert [e.link_tag for e in orphans] == [TAG0, TAG1]
    for event in orphans:
        assert len(event.client_order_ids) == 1
        cid = event.client_order_ids[0]
        assert cid is not None
        assert cid.isdigit()
    assert all(o.state.name == "CANCELED" for o in ib_venue.orders.values())


async def test_undecodable_orphan_tag_logs_a_warning_and_is_skipped(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    emitter: RecordingEmitter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await ib_venue.place_leg(TARGET, oco_spec().legs[0], link_tag="not-ours")
    config = LinkedOrderManagerConfig(enabled=True, cancel_orphans=True)
    fresh = build(ib_venue, codec, clock, SpyStore(), emitter, config)
    caplog.set_level(logging.WARNING, logger=MANAGER_LOGGER)
    await fresh.recover([TARGET])
    found = [w for w in warnings_of(caplog) if "undecodable link tag" in w]
    assert len(found) == 1
    assert TARGET in found[0]
    assert "not-ours" in found[0]
    assert events(emitter, K.ORPHAN_FOUND) == []
    assert ib_venue.calls("cancel_leg") == []


async def test_undecodable_tag_warns_once_per_manager_across_recovers(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await ib_venue.place_leg(TARGET, oco_spec().legs[0], link_tag="not-ours")
    fresh = build(ib_venue, codec, clock, SpyStore())
    caplog.set_level(logging.DEBUG, logger=MANAGER_LOGGER)
    await fresh.recover([TARGET])
    await fresh.recover([TARGET])
    assert len([w for w in warnings_of(caplog) if "undecodable link tag" in w]) == 1
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG and "undecodable" in r.msg]
    assert len(debug) == 1


async def test_kraken_like_venue_behaves_as_before_with_no_new_warnings(
    kraken_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    emitter: RecordingEmitter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = SpyStore(kraken_venue.call_log)
    caplog.set_level(logging.WARNING, logger=MANAGER_LOGGER)
    await build(kraken_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    fresh = build(kraken_venue, codec, clock, store, emitter)
    await fresh.recover([TARGET])
    assert fresh.get_handle("1").state is S.ARMED
    assert [leg(fresh, i).client_order_id for i in (0, 1)] == [TAG0, TAG1]
    assert events(emitter, K.DEGRADED) == []
    orphan_config = LinkedOrderManagerConfig(enabled=True, cancel_orphans=True)
    orphan_mgr = build(kraken_venue, codec, clock, SpyStore(), emitter, orphan_config)
    await orphan_mgr.recover([TARGET])
    assert sorted(c[2] for c in kraken_venue.calls("cancel_leg")) == [TAG0, TAG1]
    found = events(emitter, K.ORPHAN_FOUND)
    assert sorted(str(e.link_tag) for e in found) == [TAG0, TAG1]  # not vacuous
    for event in found:
        assert event.target == TARGET
        assert event.client_order_ids == (event.link_tag,)
        assert event.filled == (D(0),)
    assert warnings_of(caplog) == []


async def test_kraken_like_write_ahead_adoption_is_silent(
    kraken_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = SpyStore(kraken_venue.call_log)
    manager = build(kraken_venue, codec, clock, store)
    kraken_venue.hold("place_leg")
    task = spawn(manager.place_oco(TARGET, oco_spec()))
    await spin()
    task.cancel()  # crash: the reply never arrives
    await asyncio.gather(task, return_exceptions=True)
    kraken_venue.release_all("place_leg")
    caplog.set_level(logging.WARNING, logger=MANAGER_LOGGER)
    fresh = build(kraken_venue, codec, clock, store)
    await fresh.recover([TARGET])
    assert leg(fresh, 0).client_order_id == TAG0
    assert warnings_of(caplog) == []


MIGRATING = "migrating leg cid to link tag"


async def test_recover_migrates_an_obsolete_stored_cid_to_the_link_tag(
    kraken_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = SpyStore(kraken_venue.call_log)
    await build(kraken_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    stored = store.load_all()[0]
    legs = (replace(stored.legs[0], client_order_id="123"), stored.legs[1])
    store.save(replace(stored, legs=legs))
    caplog.set_level(logging.WARNING, logger=MANAGER_LOGGER)
    fresh = build(kraken_venue, codec, clock, store)
    await fresh.recover([TARGET])
    assert leg(fresh, 0).client_order_id == TAG0
    assert fresh._by_cid[TAG0] == 1  # noqa: SLF001
    assert "123" not in fresh._by_cid  # noqa: SLF001
    assert store.load_all()[0].legs[0].client_order_id == TAG0
    assert len([w for w in warnings_of(caplog) if MIGRATING in w]) == 1
    assert R.LINK_BROKEN not in record(fresh).degraded_reasons
    assert fresh.get_handle("1").state is S.ARMED


async def test_buffered_fill_survives_a_failed_adoption_save_and_replays_later(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = build(ib_venue, codec, clock, store)
    ib_venue.script_place("unknown")
    await manager.place_oco(TARGET, oco_spec())
    await manager.on_fill(tag_fill(TAG0, 1))
    assert len(manager._buffer) == 1  # noqa: SLF001
    real_save = store.save
    failures: list[str] = []

    def flaky_save(rec: object) -> None:
        adopting = rec.legs[0].client_order_id == TAG0  # type: ignore[attr-defined]
        if adopting and not failures:
            failures.append("boom")
            raise OSError(failures[0])
        real_save(rec)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "save", flaky_save)
    clock.advance(1.0)
    with pytest.raises(OSError, match="boom"):
        await manager.tick()
    assert len(manager._buffer) == 1  # noqa: SLF001
    assert leg(manager, 0).client_order_id is None
    clock.advance(10.0)  # past the retry backoff
    await manager.tick()
    assert leg(manager, 0).client_order_id == TAG0
    assert leg(manager, 0).filled == D(1)
    assert len(manager._buffer) == 0  # noqa: SLF001


async def test_tagless_snapshot_falls_back_to_the_cid_match(
    kraken_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    emitter: RecordingEmitter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = SpyStore(kraken_venue.call_log)
    await build(kraken_venue, codec, clock, store).place_oco(TARGET, oco_spec())
    real_list = kraken_venue.list_open_legs

    async def tagless(target: str) -> list[LegSnapshot]:
        return [replace(s, link_tag=None) for s in await real_list(target)]

    monkeypatch.setattr(kraken_venue, "list_open_legs", tagless)
    fresh = build(kraken_venue, codec, clock, store, emitter)
    matched: list[int] = []
    real_match = fresh._match_leg  # noqa: SLF001

    async def spy_match(group: object, index: int, snap: LegSnapshot) -> None:
        assert snap.link_tag is None
        matched.append(index)
        await real_match(group, index, snap)  # type: ignore[arg-type]

    monkeypatch.setattr(fresh, "_match_leg", spy_match)
    await fresh.recover([TARGET])
    assert sorted(matched) == [0, 1]
    assert R.LINK_BROKEN not in record(fresh).degraded_reasons
    assert events(emitter, K.ORPHAN_FOUND) == []
    assert fresh.get_handle("1").state is S.ARMED


async def test_tagless_snapshot_with_an_unknown_cid_is_skipped(
    kraken_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    emitter: RecordingEmitter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await kraken_venue.place_leg(TARGET, oco_spec().legs[0], link_tag=TAG0)
    real_list = kraken_venue.list_open_legs

    async def tagless(target: str) -> list[LegSnapshot]:
        return [replace(s, link_tag=None) for s in await real_list(target)]

    monkeypatch.setattr(kraken_venue, "list_open_legs", tagless)
    config = LinkedOrderManagerConfig(enabled=True, cancel_orphans=True)
    fresh = build(kraken_venue, codec, clock, SpyStore(), emitter, config)
    await fresh.recover([TARGET])
    assert events(emitter, K.ORPHAN_FOUND) == []
    assert kraken_venue.calls("cancel_leg") == []


class _IntOrStrCodec:
    """Encodes ints; decodes either the int or its decimal str form."""

    def __init__(self) -> None:
        self._inner = Int32LinkIdCodec()

    def encode(self, group_id: int, leg_index: int) -> int:
        tag = self._inner.encode(group_id, leg_index)
        assert isinstance(tag, int)
        return tag

    def decode(self, tag: int | str) -> tuple[int, int] | None:
        return self._inner.decode(int(tag))


async def test_snapshot_str_tag_matches_stored_int_tag(
    clock: ManualClock,
    emitter: RecordingEmitter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    venue = FakeEmulationVenue(tag_cids=True)
    codec = _IntOrStrCodec()
    store = SpyStore(venue.call_log)
    await build(venue, codec, clock, store).place_oco(TARGET, oco_spec())  # type: ignore[arg-type]
    assert isinstance(store.load_all()[0].legs[0].link_tag, int)  # stored: int
    real_snapshot = venue.snapshot
    monkeypatch.setattr(
        venue,
        "snapshot",
        lambda cid: replace(real_snapshot(cid), link_tag=str(real_snapshot(cid).link_tag)),
    )
    assert isinstance((await venue.list_open_legs(TARGET))[0].link_tag, str)  # snapshot: str
    fresh = build(venue, codec, clock, store, emitter)  # type: ignore[arg-type]
    await fresh.recover([TARGET])
    assert R.LINK_BROKEN not in record(fresh).degraded_reasons
    assert events(emitter, K.ORPHAN_FOUND) == []
    assert fresh.get_handle("1").state is S.ARMED


async def test_orphan_in_default_fake_mode_is_actually_cancelled(
    codec: StringLinkIdCodec, clock: ManualClock, emitter: RecordingEmitter
) -> None:
    venue = FakeEmulationVenue()  # default mode: cids are fake-N, not the tag
    await build(venue, codec, clock, SpyStore(venue.call_log)).place_oco(TARGET, oco_spec())
    config = LinkedOrderManagerConfig(enabled=True, cancel_orphans=True)
    fresh = build(venue, codec, clock, SpyStore(), emitter, config)
    await fresh.recover([TARGET])
    assert len(events(emitter, K.ORPHAN_FOUND)) == 2
    assert all(o.state.name == "CANCELED" for o in venue.orders.values())


async def test_undecodable_dedup_cap_logs_one_warning_then_debug(
    ib_venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "_UNDECODABLE_WARN_CAP", 2)
    for name in ("not-ours-1", "not-ours-2", "not-ours-3", "not-ours-4"):
        await ib_venue.place_leg(TARGET, oco_spec().legs[0], link_tag=name)
    fresh = build(ib_venue, codec, clock, SpyStore())
    caplog.set_level(logging.DEBUG, logger=MANAGER_LOGGER)
    await fresh.recover([TARGET])
    await fresh.recover([TARGET])
    warns = warnings_of(caplog)
    assert len([w for w in warns if "undecodable link tag" in w]) == 2
    capped = [w for w in warns if "undecodable-tag dedup cap reached; further ones at DEBUG" in w]
    assert len(capped) == 1
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG and "undecodable" in r.msg]
    assert any("not-ours-3" in r.getMessage() for r in debug)
    assert any("not-ours-4" in r.getMessage() for r in debug)
