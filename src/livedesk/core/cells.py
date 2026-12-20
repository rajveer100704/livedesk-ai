"""Single-writer state cells.

A :class:`StateCell` holds one immutable value (a frozen dataclass). Exactly one
component may write it: :meth:`StateCell.claim_writer` hands out a :class:`Writer`
once, and a second claim raises. Any number of readers call :meth:`StateCell.get`.

Under asyncio, replacing the reference to a frozen object is atomic. Readers always see
a complete old or a complete new value, so cells need no locks. Several cells read
in one synchronous block (no ``await`` in between) form a consistent snapshot.
"""

from __future__ import annotations

from collections.abc import Callable


class WriterAlreadyClaimedError(RuntimeError):
    pass


class StateCell[T]:
    __slots__ = ("_owner", "_value", "_version", "name")

    def __init__(self, name: str, initial: T) -> None:
        self.name = name
        self._value = initial
        self._version = 0
        self._owner: str | None = None

    def get(self) -> T:
        return self._value

    @property
    def version(self) -> int:
        """Incremented on every write; lets readers detect change cheaply."""
        return self._version

    @property
    def owner(self) -> str | None:
        return self._owner

    def claim_writer(self, owner: str) -> Writer[T]:
        if self._owner is not None:
            raise WriterAlreadyClaimedError(
                f"state cell {self.name!r} is already written by {self._owner!r}; "
                f"{owner!r} may only read it"
            )
        self._owner = owner
        return Writer(self)


class Writer[T]:
    """The only handle that can change a :class:`StateCell`."""

    __slots__ = ("_cell",)

    def __init__(self, cell: StateCell[T]) -> None:
        self._cell = cell

    @property
    def cell(self) -> StateCell[T]:
        return self._cell

    def get(self) -> T:
        return self._cell._value

    def set(self, value: T) -> T:
        self._cell._value = value
        self._cell._version += 1
        return value

    def update(self, fn: Callable[[T], T]) -> T:
        return self.set(fn(self._cell._value))
