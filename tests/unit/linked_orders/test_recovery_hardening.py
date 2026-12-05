"""Regression tests for crash-recovery and persistence-failure edge cases (F5-F10)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from data_type_primitives import OrderState

from strategy_framework.linked_orders.state import durable, mark_link_broken
from strategy_framework.linked_orders.types import DegradedReason as R
from strategy_framework.linked_orders.types import GroupState as S
from strategy_framework.linked_orders.types import LegRecord, LegStatus
from strategy_framework.testing.fake_linked_venue import RecordingEmitter
from tests.unit.linked_orders.builders import Sim, bracket_spec, oco_spec
from tests.unit.linked_orders.manager_helpers import (
    TARGET,
    SpyStore,
    leg,
    make_manager,
    record,
    spawn,
    spin,
)

if TYPE_CHECKING:
    from strategy_framework.linked_orders.manager import EmulatedLinkedOrderManager
    from strategy_framework.linked_orders.types import GroupRecord
    from strategy_framework.testing.fake_linked_venue import (
        FakeEmulationVenue,
        ManualClock,
        StringLinkIdCodec,
    )

D = Decimal
LS = LegStatus


async def test_cancel_requested_without_outcome_is_reissued_after_restart(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    durable_store: SpyStore,
) -> None:
    """F5: a crash between persisting cancel_requested and sending the cancel."""
    await manager.place_oco(TARGET, oco_spec())
    stored = durable_store.load_all()[0]
    legs = (stored.legs[0], replace(stored.legs[1], cancel_requested=True))
    durable_store.save(replace(stored, legs=legs))
    venue.fill("fake-1", 1)
    fresh = make_manager(venue, codec, clock, None, durable_store)
    await fresh.recover([TARGET])
    assert [c[2] for c in venue.calls("cancel_leg")] == ["hbl-1-1"]
    assert venue.orders["fake-2"].state.name == "CANCELED"


async def test_failed_leg_without_client_id_is_not_stamped_unresolved(
    manager: EmulatedLinkedOrderManager,
    clock: ManualClock,
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    durable_store: SpyStore,
) -> None:
    """F7: a rejected leg never reached the venue; nothing to wait for."""
    await manager.place_oco(TARGET, oco_spec())
    stored = durable_store.load_all()[0]
    failed = replace(stored.legs[1], status=LS.FAILED, client_order_id=None, link_tag=None)
    fresh = make_manager(venue, codec, clock, None, durable_store)
    group = fresh._load(replace(stored, legs=(stored.legs[0], failed)), clock.time())  # noqa: SLF001
    assert group.record.legs[1].unresolved_since is None
    assert group.record.legs[0].unresolved_since is not None


async def test_save_failure_rolls_back_the_adopted_record(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F6: a failed persist must not leave the in-memory record ahead of the store."""
    await manager.place_oco(TARGET, oco_spec())
    before = record(manager)

    def boom(_record: object) -> None:
        raise OSError

    monkeypatch.setattr(durable_store, "save", boom)
    with pytest.raises(OSError):
        await manager.on_fill(venue.fill("fake-1", 1))
    assert record(manager) == before
    assert leg(manager, 0).filled == D(0)


async def test_degraded_bracket_with_filled_entry_places_remaining_exits_on_restart(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    durable_store: SpyStore,
) -> None:
    """F10: DEGRADED still allows placing the remaining exits, so _resume must drive them.

    The entry is already resolved when `_resume` runs, so no earlier transition schedules the
    drive: only the DEGRADED entry of the `_resume` state tuple can.
    """
    await manager.place_bracket(TARGET, bracket_spec())
    stored = durable_store.load_all()[0]
    entry = replace(stored.legs[0], status=LS.FILLED, filled=D(2))
    degraded = replace(
        stored,
        state=S.DEGRADED,
        degraded_reasons=frozenset({R.EXIT_PLACEMENT_FAILED}),
        legs=(entry,),
    )
    fresh = make_manager(venue, codec, clock, None, durable_store)
    group = fresh._load(degraded, clock.time())  # noqa: SLF001
    resolved = replace(group.record.legs[0], unresolved_since=None)
    group.record = replace(group.record, legs=(resolved,))
    await fresh._resume(group)  # noqa: SLF001
    assert len(venue.calls("place_leg")) == 3


async def test_live_entry_fill_while_degraded_places_the_exits_without_restart(
    manager: EmulatedLinkedOrderManager, venue: FakeEmulationVenue
) -> None:
    """F9: DEGRADED blocks new entries, never the protective exits of a filled entry."""
    await manager.place_bracket(TARGET, bracket_spec())
    group = manager._groups[1]  # noqa: SLF001
    group.record = replace(
        group.record, state=S.DEGRADED, degraded_reasons=frozenset({R.LINK_BROKEN})
    )
    venue.fill("fake-1", 2)
    await manager.on_order_update(venue.update("fake-1", OrderState.FILLED))
    assert len(venue.calls("place_leg")) == 3
    assert len(record(manager).legs) == 3


def test_degrading_while_entry_working_does_not_seal_the_exits() -> None:
    """F9: a later entry fill must still be able to get its exits."""
    sim = Sim(bracket_spec()).place(0)
    assert sim.rec.state is S.ENTRY_WORKING
    sim._apply(mark_link_broken(sim.rec, 0, "x", sim.now))  # noqa: SLF001
    assert sim.rec.state is S.DEGRADED
    assert len(sim.rec.legs) == 1


def test_canceled_entry_with_fills_waits_for_a_terminal_poll() -> None:
    """F8: a stale OPEN poll must not resolve a CANCELED entry whose fill may be incomplete."""
    sim = Sim(bracket_spec()).place(0).fill(0, 1).update(0, OrderState.CANCELED)
    sim.snap(0, OrderState.OPEN, 1)
    assert sim.leg(0).unresolved_since is not None
    assert sim.rec.state is S.ENTRY_WORKING
    sim.snap(0, OrderState.CANCELED, 2)
    assert sim.leg(0).unresolved_since is None
    assert sim.leg(0).filled == D(2)
    assert sim.rec.state is S.EXITS_PLACING


def test_canceled_entry_stays_unresolved_on_a_zero_fill_open_poll() -> None:
    """H4: a stale zero-fill OPEN poll must not close the bracket over a possible late fill."""
    sim = Sim(bracket_spec()).place(0).update(0, OrderState.CANCELED)
    assert sim.leg(0).unresolved_since is not None
    sim.snap(0, OrderState.OPEN, 0)
    assert sim.leg(0).unresolved_since is not None
    assert sim.rec.state is S.ENTRY_WORKING
    assert not sim.deleted
    sim.snap(0, OrderState.CANCELED, 0)
    assert sim.leg(0).unresolved_since is None
    assert sim.rec.state is S.CANCELED


# --------------------------------------------------------------------------- review round 2


def _fail_when(
    store: SpyStore, monkeypatch: pytest.MonkeyPatch, armed: list[bool], when: object
) -> None:
    """Make `store.save` raise OSError while `armed[0]` and `when(record)` hold."""
    real_save = store.save

    def flaky(rec: GroupRecord) -> None:
        if armed[0] and when(rec):  # type: ignore[operator]
            raise OSError
        real_save(rec)

    monkeypatch.setattr(store, "save", flaky)


async def test_live_exit_found_on_recovery_is_adopted_not_resubmitted(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    durable_store: SpyStore,
) -> None:
    """H1: a matched live exit occupies its slot; recovery places only the missing exit."""
    await manager.place_bracket(TARGET, bracket_spec())
    venue.fill("fake-1", 2)
    await venue.place_leg(TARGET, bracket_spec().legs[1], link_tag="hbl-1-1")
    fresh = make_manager(venue, codec, clock, None, durable_store)
    await fresh.recover([TARGET])
    tags = [call[3] for call in venue.calls("place_leg")]
    assert tags.count("hbl-1-1") == 1
    assert tags.count("hbl-1-2") == 1
    assert leg(fresh, 1).client_order_id == "hbl-1-1"
    assert len(record(fresh).legs) == 3


async def test_failed_exit_save_keeps_the_drive_scheduled(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2: a failed write-ahead save must not strand the exits; the next tick retries."""
    await manager.place_bracket(TARGET, bracket_spec())
    armed = [True]
    _fail_when(durable_store, monkeypatch, armed, lambda rec: len(rec.legs) > 1)
    with pytest.raises(OSError):
        await manager.on_fill(venue.fill("fake-1", 2))
    assert manager._groups[1].drive_pending  # noqa: SLF001
    armed[0] = False
    await manager.tick()
    assert len(venue.calls("place_leg")) == 3


async def test_failed_cancel_result_save_does_not_strand_the_queued_cancels(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H3: unsent cancels must not keep a durable cancel_requested nobody will act on."""
    await manager.place_oco(TARGET, oco_spec(3))
    armed = [True]
    _fail_when(
        durable_store, monkeypatch, armed, lambda rec: rec.legs[1].cancel_outcome is not None
    )
    with pytest.raises(OSError):
        await manager.on_fill(venue.fill("fake-1", 1))
    assert venue.orders["fake-3"].state is OrderState.OPEN
    armed[0] = False
    await manager.tick()
    assert venue.orders["fake-2"].state is OrderState.CANCELED
    assert venue.orders["fake-3"].state is OrderState.CANCELED


async def test_failed_fill_save_does_not_swallow_the_fill_id(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1: a fill whose save failed must be accepted again when the venue re-sends it."""
    await manager.place_oco(TARGET, oco_spec())
    fill = venue.fill("fake-1", 1, fill_id="f1")
    armed = [True]
    _fail_when(durable_store, monkeypatch, armed, lambda _rec: True)
    with pytest.raises(OSError):
        await manager.on_fill(fill)
    armed[0] = False
    await manager.on_fill(fill)
    assert leg(manager, 0).filled == D(1)


async def test_failed_reply_save_keeps_the_buffered_reports(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1: reports buffered for a pending reply survive a failed save of that reply."""
    venue.hold("place_leg")
    task = spawn(manager.place_bracket(TARGET, bracket_spec()))
    await spin()
    await manager.on_fill(venue.fill("fake-1", 1, fill_id="f1"))  # id unknown yet: buffered
    assert len(manager._buffer) == 1  # noqa: SLF001
    _fail_when(durable_store, monkeypatch, [True], lambda _rec: True)
    venue.release("place_leg")
    with pytest.raises(OSError):
        await task
    assert len(manager._buffer) == 1  # noqa: SLF001


async def test_failed_delete_leaves_memory_on_the_stored_record(
    manager: EmulatedLinkedOrderManager,
    durable_store: SpyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2: a failed Delete must not leave the new record installed over the stored one."""
    handle = await manager.place_oco(TARGET, oco_spec())

    def boom(_group_id: int) -> None:
        raise OSError

    monkeypatch.setattr(durable_store, "delete", boom)
    with pytest.raises(OSError):
        await manager.cancel_linked(handle)
    stored = durable_store.load_all()[0]
    # unsent cancel flags may be cleared in memory (H3); what the store knows must match
    assert [(lg.status, lg.cancel_outcome) for lg in record(manager).legs] == [
        (lg.status, lg.cancel_outcome) for lg in stored.legs
    ]
    assert record(manager).state is stored.state
    assert not manager._groups[1].closed  # noqa: SLF001


class _CancellingEmitter(RecordingEmitter):
    armed = False

    def emit(self, event_type: str, payload: object) -> None:
        if self.armed:
            raise asyncio.CancelledError
        super().emit(event_type, payload)


async def test_emitter_cancellation_after_a_saved_snapshot_does_not_roll_back(
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    durable_store: SpyStore,
) -> None:
    """M2: once the save succeeded, memory keeps the saved record."""
    emitter = _CancellingEmitter()
    manager = make_manager(venue, codec, clock, emitter, durable_store)
    await manager.place_oco(TARGET, oco_spec())
    venue.fill("fake-1", 1)
    emitter.armed = True
    with pytest.raises(asyncio.CancelledError):
        await manager._apply_snapshot(  # noqa: SLF001
            manager._groups[1],  # noqa: SLF001
            0,
            venue.snapshot("fake-1"),
        )
    assert leg(manager, 0).filled == D(1)
    assert durable(record(manager)) == durable_store.load_all()[0]


async def test_sealed_degraded_bracket_from_the_store_places_its_exits(
    manager: EmulatedLinkedOrderManager,
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    clock: ManualClock,
    durable_store: SpyStore,
) -> None:
    """M3: NOT_PLACED placeholders of an old sealed DEGRADED record must not block the exits."""
    await manager.place_bracket(TARGET, bracket_spec())
    stored = durable_store.load_all()[0]
    specs = bracket_spec().ordered_legs()
    placeholders = tuple(
        LegRecord(i, specs[i].role, None, None, LS.NOT_PLACED, D(0), D(0)) for i in (1, 2)
    )
    durable_store.save(
        replace(
            stored,
            state=S.DEGRADED,
            degraded_reasons=frozenset({R.LINK_BROKEN}),
            legs=(replace(stored.legs[0], status=LS.FILLED, filled=D(2)), *placeholders),
        )
    )
    venue.fill("fake-1", 2)
    fresh = make_manager(venue, codec, clock, None, durable_store)
    await fresh.recover([TARGET])
    assert [call[3] for call in venue.calls("place_leg")][1:] == ["hbl-1-1", "hbl-1-2"]
    assert [lg.status for lg in record(fresh).legs][1:] == [LS.OPEN, LS.OPEN]
