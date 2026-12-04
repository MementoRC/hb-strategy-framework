"""Volatile group ids (no allocator, no durable HWM store, no opt-out) fail closed (#108)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from strategy_framework.linked_orders import VolatileGroupIdError, VolatileStoreError
from strategy_framework.linked_orders.config import LinkedOrderManagerConfig
from strategy_framework.linked_orders.manager import EmulatedLinkedOrderManager
from strategy_framework.linked_orders.protocols import GroupIdHighWaterStore
from strategy_framework.linked_orders.store import InMemoryLinkedGroupStore
from tests.unit.linked_orders.builders import oco_spec
from tests.unit.linked_orders.test_group_id_allocator import FakeAllocator

if TYPE_CHECKING:
    from strategy_framework.linked_orders.protocols import GroupIdAllocator, LinkedGroupStore
    from strategy_framework.linked_orders.types import GroupRecord
    from strategy_framework.testing.fake_linked_venue import FakeEmulationVenue, StringLinkIdCodec

LOGGER = "strategy_framework.linked_orders.manager"


class PlainStore:
    """Durable `LinkedGroupStore` without the high-water capability."""

    durable = True

    def __init__(self) -> None:
        self._records: dict[int, GroupRecord] = {}

    def save(self, record: GroupRecord) -> None:
        self._records[record.group_id] = record

    def load_all(self) -> list[GroupRecord]:
        return list(self._records.values())

    def delete(self, group_id: int) -> None:
        self._records.pop(group_id, None)


class PlainHwmStore(PlainStore):
    """Durable store with the high-water capability and no `group_id_hwm_durable` attribute."""

    def __init__(self) -> None:
        super().__init__()
        self._hwm: int | None = None

    def load_group_id_hwm(self) -> int | None:
        return self._hwm

    def save_group_id_hwm(self, group_id: int) -> None:
        self._hwm = group_id


class SubclassedMemoryStore(InMemoryLinkedGroupStore):
    """Subclass of the in-memory store: still volatile."""


def _build(
    venue: FakeEmulationVenue,
    codec: StringLinkIdCodec,
    *,
    store: LinkedGroupStore | None = None,
    allocator: GroupIdAllocator | None = None,
    allow_store: bool = False,
    allow_ids: bool = False,
) -> EmulatedLinkedOrderManager:
    config = LinkedOrderManagerConfig(
        enabled=True, allow_volatile_store=allow_store, allow_volatile_group_ids=allow_ids
    )
    return EmulatedLinkedOrderManager(
        venue, codec, config, store=store or PlainHwmStore(), allocator=allocator
    )


def _messages(caplog: pytest.LogCaptureFixture, needle: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if needle in r.getMessage()]


def test_default_flag_is_false() -> None:
    assert LinkedOrderManagerConfig().allow_volatile_group_ids is False


def test_in_memory_store_without_allocator_raises(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec
) -> None:
    with pytest.raises(VolatileGroupIdError) as info:
        _build(venue, codec, store=InMemoryLinkedGroupStore())
    message = str(info.value)
    for needle in ("allocator=", "GroupIdHighWaterStore", "allow_volatile_store=True"):
        assert needle in message
    assert isinstance(info.value, VolatileStoreError)


def test_default_store_without_allocator_raises(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec
) -> None:
    with pytest.raises(VolatileGroupIdError):
        EmulatedLinkedOrderManager(venue, codec, LinkedOrderManagerConfig(enabled=True))


def test_subclass_raises(venue: FakeEmulationVenue, codec: StringLinkIdCodec) -> None:
    with pytest.raises(VolatileGroupIdError):
        _build(venue, codec, store=SubclassedMemoryStore())


def test_allocator_does_not_raise(venue: FakeEmulationVenue, codec: StringLinkIdCodec) -> None:
    _build(venue, codec, store=InMemoryLinkedGroupStore(), allocator=FakeAllocator())


def test_allow_volatile_store_accepts_volatile_ids(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _build(venue, codec, store=InMemoryLinkedGroupStore(), allow_store=True)
    assert len(_messages(caplog, "can repeat after a restart")) == 1
    assert not _messages(caplog, "deprecated")


def test_durable_store_without_hwm_raises(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec
) -> None:
    store = PlainStore()
    assert store.durable
    assert not isinstance(store, GroupIdHighWaterStore)
    with pytest.raises(VolatileGroupIdError):
        _build(venue, codec, store=store)


def test_durable_hwm_store_passes_silently(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    store = PlainHwmStore()
    assert isinstance(store, GroupIdHighWaterStore)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        _build(venue, codec, store=store)
    assert not caplog.records


def test_hwm_durable_override_false_raises_and_logs_deprecation(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    store = PlainHwmStore()
    store.group_id_hwm_durable = False
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(VolatileGroupIdError):
        _build(venue, codec, store=store)
    assert len(_messages(caplog, "group_id_hwm_durable is deprecated")) == 1


def test_hwm_durable_override_true_is_honoured_and_logs_deprecation(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    store = PlainHwmStore()
    store.durable = False  # type: ignore[misc]
    store.group_id_hwm_durable = True
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _build(venue, codec, store=store)
    assert len(_messages(caplog, "group_id_hwm_durable is deprecated")) == 1


def test_deprecated_flag_waives_id_check_and_logs_deprecation(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _build(venue, codec, store=InMemoryLinkedGroupStore(), allow_ids=True)
    assert len(_messages(caplog, "allow_volatile_group_ids is deprecated")) == 1


def test_allocator_mode_still_logs_deprecations(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec, caplog: pytest.LogCaptureFixture
) -> None:
    store = PlainHwmStore()
    store.group_id_hwm_durable = True
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _build(venue, codec, store=store, allocator=FakeAllocator(), allow_ids=True)
    assert len(_messages(caplog, "group_id_hwm_durable is deprecated")) == 1
    assert len(_messages(caplog, "allow_volatile_group_ids is deprecated")) == 1
    assert not _messages(caplog, "can repeat after a restart")


async def test_hwm_override_does_not_bypass_placement_gate(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec
) -> None:
    store = PlainHwmStore()
    store.durable = False  # type: ignore[misc]
    store.group_id_hwm_durable = True
    manager = _build(venue, codec, store=store)
    with pytest.raises(VolatileStoreError):
        await manager.place_oco("BTC-USDT", oco_spec())


async def test_deprecated_flag_does_not_bypass_placement_gate(
    venue: FakeEmulationVenue, codec: StringLinkIdCodec
) -> None:
    manager = _build(venue, codec, store=InMemoryLinkedGroupStore(), allow_ids=True)
    with pytest.raises(VolatileStoreError):
        await manager.place_oco("BTC-USDT", oco_spec())
