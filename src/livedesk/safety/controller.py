"""Safety controller: operating mode, emergency stop and dispatch blocking.

The controller is the single writer of :class:`~livedesk.core.state.SafetyState`.

Emergency stop (D-008):

* :meth:`SafetyController.emergency_stop` is **synchronous**. It latches the flag, then
  calls every registered trip handler in order (cancel in-flight actuation, purge the
  queue, cancel inference, optionally end the session). It never awaits and never
  waits for a lock, so it stays responsive while a long action is running.
* Once latched, :meth:`admission_rejection` refuses every action until an explicit
  :meth:`reset`. Admission checks this flag atomically (invariant I2).
* A trip handler that raises does not stop the remaining handlers. The errors are
  collected and re-raised together as an ``ExceptionGroup`` after all handlers have
  run. The latch is set before any handler runs, so a failing handler can never
  leave execution enabled.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from enum import StrEnum

from livedesk.core.cells import Writer
from livedesk.core.events import EventBus, EventKind
from livedesk.core.state import OperatingMode, SafetyState


class SafetyVerdict(StrEnum):
    EMERGENCY_STOP = "EMERGENCY_STOP"
    OBSERVE_ONLY = "OBSERVE_ONLY"
    DISPATCH_BLOCKED = "DISPATCH_BLOCKED"


TripHandler = Callable[[str], None]


class SafetyController:
    def __init__(self, writer: Writer[SafetyState], bus: EventBus) -> None:
        self._w = writer
        self._bus = bus
        self._handlers: list[tuple[str, TripHandler]] = []

    @property
    def state(self) -> SafetyState:
        return self._w.get()

    def on_emergency_stop(self, name: str, handler: TripHandler) -> None:
        self._handlers.append((name, handler))

    def emergency_stop(self, reason: str) -> None:
        if self.state.estop_latched:
            return
        self._w.update(lambda s: replace(s, estop_latched=True, estop_reason=reason))
        self._bus.publish(EventKind.EMERGENCY_STOP, reason=reason)
        errors: list[Exception] = []
        for _name, handler in tuple(self._handlers):
            try:
                handler(reason)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise ExceptionGroup("emergency-stop handlers failed (latch is set)", errors)

    def reset(self) -> None:
        """Explicit user reset of a latched emergency stop."""
        if not self.state.estop_latched:
            return
        self._w.update(lambda s: replace(s, estop_latched=False, estop_reason=None))
        self._bus.publish(EventKind.EMERGENCY_RESET)

    def set_mode(self, mode: OperatingMode) -> None:
        old = self.state.mode
        if old is mode:
            return
        self._w.update(lambda s: replace(s, mode=mode))
        self._bus.publish(EventKind.MODE_CHANGED, previous=old.value, mode=mode.value)

    def block_dispatch(self) -> None:
        """Used during shutdown: no new action may be admitted."""
        self._w.update(lambda s: replace(s, dispatch_blocked=True))

    def admission_rejection(self) -> SafetyVerdict | None:
        st = self.state
        if st.estop_latched:
            return SafetyVerdict.EMERGENCY_STOP
        if st.dispatch_blocked:
            return SafetyVerdict.DISPATCH_BLOCKED
        if st.mode is OperatingMode.OBSERVE_ONLY:
            return SafetyVerdict.OBSERVE_ONLY
        return None
