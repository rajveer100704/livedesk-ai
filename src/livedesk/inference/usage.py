"""Token usage, estimated cost, and the spending guard for real model calls (D-036).

**Cost is an estimate.** It multiplies the token counts the API reports by a price
table dated ``PRICES_AS_OF``. The bill is the authority; prices change. A model
missing from the table has an *unknown* cost (``None``), never zero.

**Budget guard.** A session using a paid model has a spending cap (``max_usd``) and a
request cap (``max_requests``). Before each request, the guard refuses if either of
these holds:

* the requests so far have reached ``max_requests``;
* spent so far + estimated input cost + a reserve of ``reserve_output_tokens`` output
  tokens would exceed ``max_usd``.

The refusal is a :class:`FatalModelError`. The session reports the inference as
failed and never falls back to another model. Overshoot is bounded: at most one
request's output beyond its reserve, which is (``max_tokens`` − reserve) × output
price.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from livedesk.inference.base import FatalModelError

PRICES_AS_OF = "2026-11-03"
CACHE_WRITE_MULTIPLIER = 1.25  # 5-minute cache writes cost 1.25× base input


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * CACHE_WRITE_MULTIPLIER


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10),
}


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def cost(self, price: Price | None) -> float | None:
        if price is None:
            return None
        return (
            self.input_tokens * price.input
            + self.output_tokens * price.output
            + self.cache_read_tokens * price.cache_read
            + self.cache_write_tokens * price.cache_write
        ) / 1e6


@dataclass(frozen=True, slots=True)
class BudgetConfig:
    max_usd: float = 0.50
    max_requests: int = 100
    reserve_output_tokens: int = 4_000

    @classmethod
    def from_env(cls) -> BudgetConfig:
        d = cls()
        return cls(
            max_usd=float(os.environ.get("LIVEDESK_BUDGET_USD", d.max_usd)),
            max_requests=int(os.environ.get("LIVEDESK_MAX_REQUESTS", d.max_requests)),
        )


class UsageMeter:
    """Per-session usage and spending guard for one model."""

    def __init__(self, model: str, budget: BudgetConfig | None = None) -> None:
        self.model = model
        self.price = PRICES.get(model)
        self.budget = budget or BudgetConfig.from_env()
        if self.price is None:
            raise FatalModelError(
                f"no price known for {model!r}: the spending cap cannot be enforced. "
                f"Add it to livedesk.inference.usage.PRICES (as of {PRICES_AS_OF})."
            )
        self.requests = 0
        self.refused = 0
        self.total = Usage()

    @property
    def spent_usd(self) -> float:
        cost = self.total.cost(self.price)
        assert cost is not None
        return cost

    def check(self, est_input_tokens: int) -> None:
        """Raise before sending a request that the budget does not allow."""
        b = self.budget
        assert self.price is not None
        if self.requests >= b.max_requests:
            self.refused += 1
            raise FatalModelError(f"budget: request cap reached ({b.max_requests} requests)")
        worst = (
            est_input_tokens * self.price.input + b.reserve_output_tokens * self.price.output
        ) / 1e6
        if self.spent_usd + worst > b.max_usd:
            self.refused += 1
            raise FatalModelError(
                f"budget: ${self.spent_usd:.4f} spent of ${b.max_usd:.2f}; the next request "
                f"may cost up to ${worst:.4f} (LIVEDESK_BUDGET_USD raises the cap)"
            )
        self.requests += 1

    def void(self) -> None:
        """The last checked request was never sent (e.g. no credentials)."""
        self.requests = max(0, self.requests - 1)

    def record(self, usage: Usage) -> None:
        t = self.total
        self.total = Usage(
            t.input_tokens + usage.input_tokens,
            t.output_tokens + usage.output_tokens,
            t.cache_read_tokens + usage.cache_read_tokens,
            t.cache_write_tokens + usage.cache_write_tokens,
        )

    def snapshot(self) -> dict[str, object]:
        return {
            "model": self.model,
            "requests": self.requests,
            "refused": self.refused,
            "input_tokens": self.total.input_tokens,
            "output_tokens": self.total.output_tokens,
            "cache_read_tokens": self.total.cache_read_tokens,
            "cache_write_tokens": self.total.cache_write_tokens,
            "estimated_cost_usd": round(self.spent_usd, 6),
            "max_usd": self.budget.max_usd,
            "prices_as_of": PRICES_AS_OF,
        }
