"""Protocols injected into the linked-order manager.

Venue I/O is async (it awaits a real outcome and may raise `OrderOutcomeUnknownError`);
codec, store, clock and emitter are sync.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Sequence

    from data_type_primitives import LegSpec

    from strategy_framework.linked_orders.types import (
        CancelOutcome,
        GroupId,
        GroupRecord,
        LegSnapshot,
        LinkTag,
    )


@runtime_checkable
class LinkedOrderIdCodec(Protocol):
    """Maps (group, leg_index) to the tag the venue attaches to the order.

    `leg_index` is the position in `spec.ordered_legs()`.
    """

    def encode(self, group_id: GroupId, leg_index: int) -> LinkTag: ...

    def decode(self, tag: LinkTag) -> tuple[GroupId, int] | None: ...


@runtime_checkable
class BoundedLinkIdCodec(Protocol):
    """Optional codec capability: the largest encodable GroupId, inclusive (e.g. int32 layouts).

    Detected with `isinstance`. The manager raises `GroupIdSpaceExhaustedError` instead of
    allocating an id above this; ids are never clamped or wrapped.
    """

    @property
    def max_group_id(self) -> GroupId: ...


@runtime_checkable
class EmulationVenue(Protocol):
    """Native single-order venue operations used to emulate the link.

    Identity contract: the venue `client_order_id` is ALWAYS the link tag (in `str` form for an
    int tag). Fills (`LegFill.client_order_id`) and order updates carry it. A venue whose native
    order handle differs (e.g. IB reports a numeric broker id) keeps that handle internal: its
    adapter resolves the tag to the handle. `LegSnapshot.link_tag` is always set, and the
    framework keys on it; `LegSnapshot.client_order_id` is informational only. The framework
    treats tags as opaque and decodes them only through the injected codec.
    """

    def supports_leg(self, target: str, leg: LegSpec) -> bool:
        """True if the venue can place this leg as a native, server-side order."""
        ...

    async def place_leg(self, target: str, leg: LegSpec, *, link_tag: LinkTag) -> str:
        """Place the leg, attaching `link_tag`, and return the link tag (`str(link_tag)`).

        A lost reply raises `OrderOutcomeUnknownError` (with `.client_order_id`, the tag, or None
        when unknown; its `str` annotation is owned by data-type-primitives, so a None here is a
        runtime value the manager already handles); any other exception means the order was
        definitely not placed.
        """
        ...

    async def cancel_leg(self, target: str, client_order_id: str) -> CancelOutcome:
        """Cancel by link tag: `client_order_id` receives the link tag (`str(link_tag)`).

        The parameter name is kept for compatibility; the adapter resolves the tag to its
        native handle.
        """
        ...

    async def get_leg(
        self,
        target: str,
        *,
        client_order_id: str | None = None,
        link_tag: LinkTag | None = None,
    ) -> LegSnapshot | None:
        """Look up by exactly one key (`client_order_id` here is the link tag in str form).

        The snapshot MUST carry `link_tag`. None means no record (NOT proof of non-placement).
        """
        ...

    async def list_open_legs(self, target: str) -> Sequence[LegSnapshot]:
        """Open legs on `target`; every snapshot MUST carry `link_tag`."""
        ...


@runtime_checkable
class LinkedGroupStore(Protocol):
    """Group persistence. A durable store is required unless explicitly waived."""

    @property
    def durable(self) -> bool: ...

    def save(self, record: GroupRecord) -> None:
        """Upsert; must be durable before returning.

        All-or-nothing: if this raises, the previous record must still be the stored one. The
        manager keeps its previous in-memory record on a raise, so a store that applied the
        write and then raised would be ahead of memory.

        One mutation per transition: the manager performs at most one `save` or `delete` per
        state transition (checked before any store call; a violation raises
        `GroupInvariantError`). That single write is the commit point: once it returned, the
        new record, its bookkeeping and its queued venue I/O are committed and never rolled
        back, even if an event emitter raises afterwards (including `CancelledError`). Only a
        raising write rolls the transition back.
        """
        ...

    def load_all(self) -> Sequence[GroupRecord]: ...

    def delete(self, group_id: GroupId) -> None:
        """Remove the record; all-or-nothing like `save`."""
        ...


@runtime_checkable
class GroupIdHighWaterStore(Protocol):
    """Optional store capability: the highest group id ever allocated, kept across restarts.

    Group ids must never repeat on an account. Some venues reject a duplicate client order id only
    among OPEN orders (e.g. Kraken `cl_ord_id`), and even then a lookup by client id can match an
    older CLOSED order and misattribute its state or fills. A store that can persist this survives
    a wiped group table. Detected with `isinstance`.

    `store.durable` covers the mark too: for a store implementing this capability it must mean
    the records AND the mark survive a restart. The optional attribute `group_id_hwm_durable`
    is DEPRECATED; if set it still overrides `store.durable` for the mark and logs a
    deprecation message at manager construction.
    """

    def load_group_id_hwm(self) -> GroupId | None:
        """The highest group id ever saved, or None if none was."""
        ...

    def save_group_id_hwm(self, group_id: GroupId) -> None:
        """Must be durable before returning."""
        ...


@runtime_checkable
class GroupIdAllocator(Protocol):
    """Injected source of group ids, shared by managers (processes, hosts) on one account.

    Async because a real implementation takes a cross-process lock and does durable I/O.
    """

    async def reserve_group_id(self) -> GroupId:
        """Atomic and durable before return; never returns the same value twice in its scope.

        May leave gaps. Raises on exhaustion or failure (the manager then fails closed).
        """
        ...


@runtime_checkable
class ClockProtocol(Protocol):
    """Time-only clock. Every `strategy_framework.protocols.ClockProtocol` also satisfies it."""

    def time(self) -> float:
        """Epoch seconds, same unit as `OrderUpdate.update_timestamp`."""
        ...


@runtime_checkable
class LinkedEventEmitter(Protocol):
    """`EventBusAdapter` satisfies this; keeps linked_orders off hb_compat."""

    def emit(self, event_type: str, payload: object) -> None: ...
