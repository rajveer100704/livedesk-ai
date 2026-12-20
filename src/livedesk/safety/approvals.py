"""Asynchronous approvals (ARCHITECTURE §7).

A request waits with **no lock held**. It is decided by the user (UI or CLI), by the
timeout (which counts as a denial), or by cancellation (e-stop, or a superseded
intent, which also counts as a denial). Every outcome is published and audited by the
caller.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from livedesk.actions.schemas import ActionProposal
from livedesk.core.clock import Clock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.timeouts import with_timeout


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    approved: bool
    by: str  # "user" | "timeout" | "cancelled:<reason>"


class ApprovalBroker:
    def __init__(self, clock: Clock, bus: EventBus, *, timeout_s: float = 30.0) -> None:
        self._clock = clock
        self._bus = bus
        self.timeout_s = timeout_s
        self._pending: dict[str, tuple[ActionProposal, asyncio.Future[ApprovalOutcome]]] = {}

    @property
    def pending(self) -> tuple[str, ...]:
        return tuple(self._pending)

    def describe_pending(self) -> list[dict[str, object]]:
        return [
            {"action_id": aid, "action": p.describe(), "intent_version": p.intent_version}
            for aid, (p, _) in self._pending.items()
        ]

    async def request(self, proposal: ActionProposal, reasons: tuple[str, ...]) -> ApprovalOutcome:
        aid = proposal.action_id
        fut: asyncio.Future[ApprovalOutcome] = asyncio.get_running_loop().create_future()
        self._pending[aid] = (proposal, fut)
        self._bus.publish(
            EventKind.APPROVAL_REQUESTED,
            intent_version=proposal.intent_version,
            action_id=aid,
            action=proposal.describe(),
            spoken=proposal.spoken(),
            reasons="; ".join(reasons)[:400],
            timeout_s=self.timeout_s,
        )
        try:
            outcome = await with_timeout(self._clock, asyncio.shield(fut), self.timeout_s)
        except TimeoutError:
            outcome = ApprovalOutcome(False, "timeout")
        finally:
            self._pending.pop(aid, None)
        self._bus.publish(
            EventKind.APPROVAL_DECIDED,
            intent_version=proposal.intent_version,
            action_id=aid,
            approved=outcome.approved,
            by=outcome.by,
        )
        return outcome

    def decide(self, action_id: str, approved: bool) -> bool:
        """Record a user decision. Returns False if nothing is pending under that id."""
        entry = self._pending.get(action_id)
        if entry is None or entry[1].done():
            return False
        entry[1].set_result(ApprovalOutcome(approved, "user"))
        return True

    def cancel_all(self, reason: str, *, below_version: int | None = None) -> int:
        """Deny pending requests (all, or those of intent versions below a bound)."""
        n = 0
        for proposal, fut in list(self._pending.values()):
            if below_version is not None and proposal.intent_version >= below_version:
                continue
            if not fut.done():
                fut.set_result(ApprovalOutcome(False, f"cancelled:{reason}"))
                n += 1
        return n
