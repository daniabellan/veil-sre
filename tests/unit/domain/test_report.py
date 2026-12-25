from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from veil.domain.investigation import Budget, Outcome, Spend, StopReason
from veil.domain.report import (
    Evidence,
    FaultType,
    Hypothesis,
    HypothesisEvent,
    HypothesisStatus,
    Mitigation,
    MitigationAction,
    Report,
    ReportDraft,
    RootCause,
)
from veil.eval.scenario import FaultType as OracleFaultType

CAUSE = RootCause(
    hypothesis_id="h1",
    component="cart",
    fault_type=FaultType.PROBE_FAILURE,
    explanation="cart fails its readiness probe and leaves the service's endpoints.",
    confidence=0.8,
)


def report(**changes: Any) -> Report:
    fields: dict[str, Any] = {
        "outcome": Outcome.COMPLETED,
        "stop_reason": StopReason.SUBMITTED,
        "draft": ReportDraft(summary="Checkout fails because cart is not ready.", root_cause=CAUSE),
        "hypotheses": (
            Hypothesis(
                id="h1",
                statement="cart is not ready",
                status=HypothesisStatus.VALIDATED,
                evidence=(Evidence(call_ids=("t3",), claim="cart pod is NotReady"),),
            ),
        ),
        "events": (
            HypothesisEvent(
                step=1, hypothesis_id="h1", from_status=None, to_status=HypothesisStatus.OPEN
            ),
            HypothesisEvent(
                step=2,
                hypothesis_id="h1",
                from_status=HypothesisStatus.OPEN,
                to_status=HypothesisStatus.VALIDATED,
                evidence=Evidence(call_ids=("t3",), claim="cart pod is NotReady"),
            ),
        ),
        "budget": Budget(),
        "spend": Spend(),
        "elapsed_s": 42.0,
    }
    fields.update(changes)
    return Report(**fields)


def test_every_oracle_fault_type_can_be_reported() -> None:
    assert {f.value for f in OracleFaultType} <= {f.value for f in FaultType}


def test_a_consistent_report_is_valid() -> None:
    assert report().draft.root_cause == CAUSE


def test_outcome_must_follow_from_the_stop_reason() -> None:
    with pytest.raises(ValidationError, match="does not follow"):
        report(outcome=Outcome.COMPLETED, stop_reason=StopReason.COST)


@pytest.mark.parametrize("status", [HypothesisStatus.OPEN, HypothesisStatus.INCONCLUSIVE])
def test_root_cause_must_rest_on_a_validated_hypothesis(status: HypothesisStatus) -> None:
    with pytest.raises(ValidationError, match="not a validated"):
        report(hypotheses=(Hypothesis(id="h1", statement="cart is not ready", status=status),))


def test_root_cause_must_rest_on_an_existing_hypothesis() -> None:
    with pytest.raises(ValidationError, match="not a validated"):
        report(hypotheses=())


def test_no_root_cause_is_a_valid_answer() -> None:
    draft = ReportDraft(summary="No cause was confirmed before the budget ran out.")
    partial = report(
        outcome=Outcome.PARTIAL,
        stop_reason=StopReason.STEPS,
        draft=draft,
        hypotheses=(),
        events=(),
    )
    assert partial.draft.root_cause is None


def test_hypothesis_ids_are_unique() -> None:
    twice = Hypothesis(id="h1", statement="cart is not ready", status=HypothesisStatus.VALIDATED)
    with pytest.raises(ValidationError, match="unique"):
        report(hypotheses=(twice, twice))


@pytest.mark.parametrize("call_id", ["3", "t0", "t-1", "call1", ""])
def test_evidence_cites_tool_call_ids(call_id: str) -> None:
    with pytest.raises(ValidationError):
        Evidence(call_ids=(call_id,), claim="x")


def test_evidence_needs_a_citation() -> None:
    with pytest.raises(ValidationError):
        Evidence(call_ids=(), claim="x")


@pytest.mark.parametrize("target", ["cart", "deployment/Cart", "secret/db", "deployment/"])
def test_mitigation_target_is_kind_and_name(target: str) -> None:
    with pytest.raises(ValidationError):
        Mitigation(action=MitigationAction.ROLLBACK, target=target, rationale="r", explanation="e")


def test_confidence_is_a_probability() -> None:
    with pytest.raises(ValidationError):
        RootCause(**{**CAUSE.model_dump(), "confidence": 1.5})


def test_draft_schema_forbids_extra_fields() -> None:
    schema = ReportDraft.model_json_schema()
    assert schema["additionalProperties"] is False
    with pytest.raises(ValidationError):
        ReportDraft.model_validate({"summary": "s", "verdict": "x"})


OPEN, VALIDATED = HypothesisStatus.OPEN, HypothesisStatus.VALIDATED
PROPOSED = HypothesisEvent(step=1, hypothesis_id="h1", from_status=None, to_status=OPEN)
PROOF = Evidence(call_ids=("t3",), claim="cart pod is NotReady")


def test_history_must_end_where_the_hypothesis_is() -> None:
    with pytest.raises(ValidationError, match="events end at open"):
        report(events=(PROPOSED,))


def test_history_must_start_with_an_open_proposal() -> None:
    skipped = HypothesisEvent(
        step=1, hypothesis_id="h1", from_status=None, to_status=VALIDATED, evidence=PROOF
    )
    with pytest.raises(ValidationError, match="proposed open"):
        report(events=(skipped,))


def test_every_change_cites_evidence() -> None:
    bare = HypothesisEvent(step=2, hypothesis_id="h1", from_status=OPEN, to_status=VALIDATED)
    with pytest.raises(ValidationError, match="cites no evidence"):
        report(events=(PROPOSED, bare))


def test_events_must_chain() -> None:
    jump = HypothesisEvent(
        step=2,
        hypothesis_id="h1",
        from_status=HypothesisStatus.INVALIDATED,
        to_status=VALIDATED,
        evidence=PROOF,
    )
    with pytest.raises(ValidationError, match="starts from invalidated"):
        report(events=(PROPOSED, jump))


def test_events_must_be_about_known_hypotheses() -> None:
    other = HypothesisEvent(step=1, hypothesis_id="h2", from_status=None, to_status=OPEN)
    with pytest.raises(ValidationError, match="unknown hypotheses"):
        report(events=(*report().events, other))


def test_a_closed_hypothesis_needs_evidence() -> None:
    closed = Hypothesis(id="h1", statement="cart is not ready", status=VALIDATED)
    with pytest.raises(ValidationError, match="without evidence"):
        report(hypotheses=(closed,))
