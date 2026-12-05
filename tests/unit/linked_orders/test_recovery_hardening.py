"""Regression tests for crash-recovery and persistence-failure edge cases (F5-F10)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from data_type_primitives import OrderState

from strategy_framework.linked_orders.state import mark_link_broken
from strategy_framework.linked_orders.types import DegradedReason as R
from strategy_framework.linked_orders.types import GroupState as S
from strategy_framework.linked_orders.types import LegStatus
from tests.unit.linked_orders.builders import Sim, bracket_spec, oco_spec
from tests.unit.linked_orders.manager_helpers import TARGET, SpyStore, leg, make_manager, record

if TYPE_CHECKING:
    from strategy_framework.linked_orders.manager import EmulatedLinkedOrderManager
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
    """F10: DEGRADED still allows placing the remaining exits, so _resume must drive them."""
    await manager.place_bracket(TARGET, bracket_spec())
    stored = durable_store.load_all()[0]
    durable_store.save(
        replace(stored, state=S.DEGRADED, degraded_reasons=frozenset({R.EXIT_PLACEMENT_FAILED}))
    )
    venue.fill("fake-1", 2)
    fresh = make_manager(venue, codec, clock, None, durable_store)
    await fresh.recover([TARGET])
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
