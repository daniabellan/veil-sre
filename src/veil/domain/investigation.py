"""Budgets, prices and spend of one investigation (see docs/agent-loop.md).

One ledger is the single source of the figures the model sees ("budget left") and the figures
the model-call spans carry, so the two always agree. Money is ``Decimal``: the cost is checked
against the provider's reported usage, and floats would drift.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

MTOK = Decimal(1_000_000)
CHARS_PER_TOKEN = 3  # conservative: dense JSON runs close to 3 characters per token


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Outcome(StrEnum):
    COMPLETED = "completed"  # the model submitted its report
    PARTIAL = "partial"  # a budget or rule ended the investigation; the report uses what it had
    FAILED = "failed"  # infrastructure failed; excluded from accuracy, not an agent failure


class StopReason(StrEnum):
    SUBMITTED = "submitted"
    STEPS = "steps"
    CONTEXT = "context"
    COST = "cost"
    WALL_CLOCK = "wall_clock"
    NO_PROGRESS = "no_progress"
    NO_TOOL_CALL = "no_tool_call"
    INFRASTRUCTURE = "infrastructure"


def outcome_of(reason: StopReason) -> Outcome:
    if reason is StopReason.SUBMITTED:
        return Outcome.COMPLETED
    if reason is StopReason.INFRASTRUCTURE:
        return Outcome.FAILED
    return Outcome.PARTIAL


def estimate_tokens(text: str) -> int:
    """A cheap estimate that leans high, without calling a token-counting API. The loop uses
    it only for text added since the provider last reported its own count."""
    return -(-len(text) // CHARS_PER_TOKEN)


class Usage(_Frozen):
    """Tokens of one model call, as the provider reports them."""

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)

    @property
    def prompt_tokens(self) -> int:
        """Every input token of the call, cached or not."""
        return self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens


class Rates(_Frozen):
    """US dollars per million tokens."""

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    cache_read: Decimal = Field(ge=0)
    cache_write: Decimal = Field(ge=0)


class ModelPrice(_Frozen):
    """Rates of one model. Above ``long_prompt_threshold`` prompt tokens, the whole call is
    billed at ``long_prompt`` rates."""

    standard: Rates
    long_prompt_threshold: int | None = Field(default=None, gt=0)
    long_prompt: Rates | None = None

    @model_validator(mode="after")
    def _long_prompt_complete(self) -> Self:
        if (self.long_prompt_threshold is None) != (self.long_prompt is None):
            raise ValueError(
                "long_prompt_threshold and long_prompt go together: give both or neither"
            )
        return self

    def rates_for(self, prompt_tokens: int) -> Rates:
        if (
            self.long_prompt is not None
            and self.long_prompt_threshold is not None
            and prompt_tokens > self.long_prompt_threshold
        ):
            return self.long_prompt
        return self.standard

    def cost(self, usage: Usage) -> Decimal:
        r = self.rates_for(usage.prompt_tokens)
        total = (
            usage.input_tokens * r.input
            + usage.output_tokens * r.output
            + usage.cache_read_input_tokens * r.cache_read
            + usage.cache_creation_input_tokens * r.cache_write
        )
        return total / MTOK

    def worst_case(self, prompt_tokens: int, max_output_tokens: int) -> Decimal:
        """Most a call can cost: every prompt token at the dearest prompt rate (a cache write
        costs more than plain input), and the full output allowance."""
        r = self.rates_for(prompt_tokens)
        prompt_rate = max(r.input, r.cache_write, r.cache_read)
        return (prompt_tokens * prompt_rate + max_output_tokens * r.output) / MTOK


class Budget(_Frozen):
    """Limits of one investigation. A step is one model call; the report call is reserved on
    top of ``max_steps`` and is exempt from ``max_prompt_tokens``, which bounds the price per
    call (not the model's context window)."""

    max_steps: int = Field(default=25, ge=1)
    max_prompt_tokens: int = Field(default=100_000, ge=1)
    max_cost_usd: Decimal = Field(default=Decimal("0.25"), gt=0)
    max_wall_clock_s: float = Field(default=600, gt=0)
    max_output_tokens: int = Field(default=16_000, ge=1)
    # Growth of the prompt between a call and the report call after it, on top of that
    # call's output: the tool results it asks for. Used only to reserve the report's cost.
    report_headroom_tokens: int = Field(default=20_000, ge=0)


class Spend(_Frozen):
    """What an investigation has used so far."""

    steps: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal(0), ge=0)

    def add(self, usage: Usage, cost: Decimal) -> Spend:
        return Spend(
            steps=self.steps + 1,
            input_tokens=self.input_tokens + usage.input_tokens,
            output_tokens=self.output_tokens + usage.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + usage.cache_read_input_tokens,
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + usage.cache_creation_input_tokens
            ),
            cost_usd=self.cost_usd + cost,
        )


def blocker(
    budget: Budget,
    spend: Spend,
    price: ModelPrice,
    *,
    next_prompt_tokens: int,
    elapsed_s: float,
) -> StopReason | None:
    """Why the next ordinary call must not be made, or None if it may.

    The cost check keeps room for the worst case of this call and of the report call after it,
    whose prompt adds this call's output and its tool results, so the report always fits.
    """
    if elapsed_s >= budget.max_wall_clock_s:
        return StopReason.WALL_CLOCK
    if spend.steps >= budget.max_steps:
        return StopReason.STEPS
    if next_prompt_tokens > budget.max_prompt_tokens:
        return StopReason.CONTEXT
    if spend.cost_usd + reserve(budget, price, next_prompt_tokens) > budget.max_cost_usd:
        return StopReason.COST
    return None


def reserve(budget: Budget, price: ModelPrice, next_prompt_tokens: int) -> Decimal:
    """Worst-case cost of the next call plus the report call that may follow it."""
    call = price.worst_case(next_prompt_tokens, budget.max_output_tokens)
    report_prompt = next_prompt_tokens + budget.max_output_tokens + budget.report_headroom_tokens
    return call + report_cost(budget, price, report_prompt)


def report_cost(budget: Budget, price: ModelPrice, report_prompt_tokens: int) -> Decimal:
    """Worst-case cost of the report call with a prompt of this size. The loop checks it again
    once a turn's results are known, since several large results can outgrow the headroom."""
    return price.worst_case(report_prompt_tokens, budget.max_output_tokens)


def budget_note(budget: Budget, spend: Spend, elapsed_s: float) -> str:
    """The line the model reads at the end of every turn."""
    return (
        f"Budget: step {spend.steps} of {budget.max_steps}; "
        f"spent ${spend.cost_usd:.4f} of ${budget.max_cost_usd}; "
        f"{int(elapsed_s)} s of {int(budget.max_wall_clock_s)} s."
    )
