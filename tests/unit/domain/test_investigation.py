from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from veil.domain.investigation import (
    Budget,
    ModelPrice,
    Outcome,
    Rates,
    Spend,
    StopReason,
    Usage,
    blocker,
    budget_note,
    estimate_tokens,
    outcome_of,
    report_cost,
    reserve,
)

# Shaped like a small model whose price rises 5x above 100k prompt tokens.
PRICE = ModelPrice(
    standard=Rates(
        input=Decimal("0.10"),
        output=Decimal("0.50"),
        cache_read=Decimal("0.01"),
        cache_write=Decimal("0.125"),
    ),
    long_prompt_threshold=100_000,
    long_prompt=Rates(
        input=Decimal("0.50"),
        output=Decimal("2.50"),
        cache_read=Decimal("0.05"),
        cache_write=Decimal("0.625"),
    ),
)


def test_cost_sums_every_kind_of_token() -> None:
    usage = Usage(
        input_tokens=10_000,
        output_tokens=2_000,
        cache_read_input_tokens=40_000,
        cache_creation_input_tokens=8_000,
    )
    # 10k*0.10 + 2k*0.50 + 40k*0.01 + 8k*0.125, per million
    assert PRICE.cost(usage) == Decimal("0.0034")


def test_long_prompt_bills_the_whole_call_at_long_rates() -> None:
    usage = Usage(input_tokens=1_000, output_tokens=1_000, cache_read_input_tokens=100_000)
    assert usage.prompt_tokens == 101_000
    assert PRICE.cost(usage) == Decimal("0.0080")  # 1k*0.5 + 1k*2.5 + 100k*0.05


def test_prompt_at_the_threshold_keeps_standard_rates() -> None:
    assert PRICE.rates_for(100_000) is PRICE.standard
    assert PRICE.rates_for(100_001) is PRICE.long_prompt


def test_spend_accumulates_steps_tokens_and_cost() -> None:
    usage = Usage(input_tokens=5, output_tokens=7, cache_read_input_tokens=3)
    spend = Spend().add(usage, Decimal("0.01")).add(usage, Decimal("0.02"))
    assert spend.steps == 2
    assert (spend.input_tokens, spend.output_tokens, spend.cache_read_input_tokens) == (10, 14, 6)
    assert spend.cost_usd == Decimal("0.03")


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [
        (StopReason.SUBMITTED, Outcome.COMPLETED),
        (StopReason.INFRASTRUCTURE, Outcome.FAILED),
        (StopReason.COST, Outcome.PARTIAL),
        (StopReason.NO_PROGRESS, Outcome.PARTIAL),
    ],
)
def test_outcome_follows_from_the_stop_reason(reason: StopReason, outcome: Outcome) -> None:
    assert outcome_of(reason) is outcome


def test_a_fresh_investigation_may_call() -> None:
    assert blocker(Budget(), Spend(), PRICE, next_prompt_tokens=5_000, elapsed_s=0) is None


def test_wall_clock_stops_first() -> None:
    reason = blocker(Budget(), Spend(), PRICE, next_prompt_tokens=10**9, elapsed_s=600)
    assert reason is StopReason.WALL_CLOCK


def test_step_limit_leaves_the_report_call_outside_it() -> None:
    budget = Budget(max_steps=3)
    spend = Spend(steps=3)
    assert blocker(budget, spend, PRICE, next_prompt_tokens=1, elapsed_s=0) is StopReason.STEPS
    assert blocker(budget, Spend(steps=2), PRICE, next_prompt_tokens=1, elapsed_s=0) is None


def test_prompt_over_the_limit_stops() -> None:
    reason = blocker(Budget(), Spend(), PRICE, next_prompt_tokens=100_001, elapsed_s=0)
    assert reason is StopReason.CONTEXT


def test_cost_cap_keeps_room_for_the_call_and_the_report() -> None:
    budget = Budget()
    need = reserve(budget, PRICE, 50_000)
    just_fits = Spend(cost_usd=budget.max_cost_usd - need)
    over = Spend(cost_usd=budget.max_cost_usd - need + Decimal("0.000001"))
    assert blocker(budget, just_fits, PRICE, next_prompt_tokens=50_000, elapsed_s=0) is None
    assert blocker(budget, over, PRICE, next_prompt_tokens=50_000, elapsed_s=0) is StopReason.COST


def test_reserve_prices_the_report_at_long_rates_when_its_prompt_crosses() -> None:
    budget = Budget()
    near = reserve(budget, PRICE, 95_000)  # the report prompt is 131k: long rates
    far = reserve(budget, PRICE, 50_000)
    assert near > 3 * far


def test_estimate_rounds_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 2  # three characters per token, rounded up


def test_budget_note_shows_spend_against_limits() -> None:
    note = budget_note(Budget(), Spend(steps=4, cost_usd=Decimal("0.0123")), 75.6)
    assert note == "Budget: step 4 of 25; spent $0.0123 of $0.25; 75 s of 600 s."


def test_worst_case_prices_the_prompt_at_the_dearest_prompt_rate() -> None:
    # Haiku-like rates: a cache write (0.125) costs more than plain input (0.10).
    price = ModelPrice(
        standard=Rates(
            input=Decimal("0.10"),
            output=Decimal("0.50"),
            cache_read=Decimal("0.01"),
            cache_write=Decimal("0.125"),
        )
    )
    all_written = Usage(input_tokens=0, output_tokens=16_000, cache_creation_input_tokens=50_000)
    assert price.cost(all_written) <= price.worst_case(50_000, 16_000)
    assert price.worst_case(50_000, 16_000) == Decimal("0.01425")


def test_long_prompt_rates_need_their_threshold() -> None:
    one = Decimal(1)
    rates = Rates(input=one, output=one, cache_read=one, cache_write=one)
    with pytest.raises(ValidationError, match="give both or neither"):
        ModelPrice(standard=rates, long_prompt_threshold=100_000)
    with pytest.raises(ValidationError, match="give both or neither"):
        ModelPrice(standard=rates, long_prompt=rates)


def test_report_cost_is_the_report_part_of_the_reserve() -> None:
    budget = Budget()
    report_prompt = 50_000 + budget.max_output_tokens + budget.report_headroom_tokens
    assert reserve(budget, PRICE, 50_000) == PRICE.worst_case(
        50_000, budget.max_output_tokens
    ) + report_cost(budget, PRICE, report_prompt)
