"""The report of one investigation, and the hypotheses behind it (see docs/agent-loop.md).

The model writes a ``ReportDraft`` through the ``submit_report`` tool; the loop adds what it
knows itself (outcome, stop reason, hypotheses, spend) to make the ``Report``. Evidence is
cited by tool-call id only: reports are stored in ``results/`` and raw telemetry stays in the
trace, where canaries and user data cannot reach a committed file.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from veil.domain.investigation import Budget, Outcome, Spend, StopReason, outcome_of

K8S_NAME = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
CALL_ID = r"^t[1-9][0-9]*$"
HYPOTHESIS_ID = r"^h[1-9][0-9]*$"
TARGET = r"^(deployment|pod|service|node)/[a-z0-9]([a-z0-9.-]*[a-z0-9])?$"

CallId = Annotated[str, Field(pattern=CALL_ID)]
K8sName = Annotated[str, Field(pattern=K8S_NAME, max_length=63)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FaultType(StrEnum):
    """Veil's own list. It holds the values the scenarios' oracles use, so grading compares
    them directly, plus ``other``; ``domain`` must not import from ``eval``."""

    ERRORS = "errors"
    LATENCY = "latency"
    CPU_SATURATION = "cpu_saturation"
    MEMORY_LEAK = "memory_leak"
    QUEUE_BACKLOG = "queue_backlog"
    UNAVAILABLE = "unavailable"
    PROBE_FAILURE = "probe_failure"
    OTHER = "other"


class HypothesisStatus(StrEnum):
    OPEN = "open"  # proposed, not settled yet
    VALIDATED = "validated"
    INVALIDATED = "invalidated"
    INCONCLUSIVE = "inconclusive"  # tested, and the evidence does not decide


class Evidence(_Frozen):
    """Tool calls that support a claim, and the claim in one sentence."""

    call_ids: tuple[CallId, ...] = Field(min_length=1, max_length=10)
    claim: str = Field(min_length=1, max_length=500)


class HypothesisEvent(_Frozen):
    """One change to a hypothesis: kept for the record and for grading transitions."""

    step: int = Field(ge=1)
    hypothesis_id: str = Field(pattern=HYPOTHESIS_ID)
    from_status: HypothesisStatus | None  # None when the hypothesis is proposed
    to_status: HypothesisStatus
    evidence: Evidence | None = None


class Hypothesis(_Frozen):
    id: str = Field(pattern=HYPOTHESIS_ID)
    statement: str = Field(min_length=1, max_length=500)
    status: HypothesisStatus = HypothesisStatus.OPEN
    evidence: tuple[Evidence, ...] = ()


class Impact(_Frozen):
    affected_services: tuple[K8sName, ...] = Field(default=(), max_length=30)
    user_facing: bool
    started_at: AwareDatetime | None = Field(
        default=None, description="Estimated start of the incident, if the evidence shows it."
    )
    description: str = Field(min_length=1, max_length=1000)


class RootCause(_Frozen):
    hypothesis_id: str = Field(
        pattern=HYPOTHESIS_ID, description="The validated hypothesis this cause rests on."
    )
    component: str = Field(
        pattern=K8S_NAME, max_length=63, description="Kubernetes name of the faulty component."
    )
    fault_type: FaultType
    explanation: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0, le=1)


class MitigationAction(StrEnum):
    ROLLBACK = "rollback"
    RESTART = "restart"
    SCALE = "scale"
    ADJUST_RESOURCES = "adjust_resources"
    CHANGE_CONFIGURATION = "change_configuration"
    OTHER = "other"


class Mitigation(_Frozen):
    """A proposal for a human. Veil never applies it; in F5 it becomes a pull request."""

    action: MitigationAction
    target: str = Field(pattern=TARGET, max_length=300, description="e.g. deployment/cart")
    rationale: str = Field(min_length=1, max_length=1000)
    explanation: str = Field(
        min_length=1, max_length=2000, description="What to do, in plain language."
    )


class ReportDraft(_Frozen):
    """What the model submits."""

    summary: str = Field(min_length=1, max_length=2000, description="Plain language.")
    impact: Impact | None = None
    root_cause: RootCause | None = None
    mitigation: Mitigation | None = None


class Report(_Frozen):
    """The final report of one investigation."""

    outcome: Outcome
    stop_reason: StopReason
    draft: ReportDraft
    hypotheses: tuple[Hypothesis, ...] = Field(default=(), max_length=10)
    events: tuple[HypothesisEvent, ...] = ()
    budget: Budget
    spend: Spend
    elapsed_s: float = Field(ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.outcome is not outcome_of(self.stop_reason):
            raise ValueError(f"outcome {self.outcome} does not follow from {self.stop_reason}")
        ids = [h.id for h in self.hypotheses]
        if len(ids) != len(set(ids)):
            raise ValueError("hypothesis ids must be unique")
        cause = self.draft.root_cause
        if cause is not None:
            status = {h.id: h.status for h in self.hypotheses}.get(cause.hypothesis_id)
            if status is not HypothesisStatus.VALIDATED:
                raise ValueError(
                    f"root cause rests on {cause.hypothesis_id}, which is not a validated "
                    "hypothesis"
                )
        _check_history(self.hypotheses, self.events)
        return self


def _check_history(hypotheses: tuple[Hypothesis, ...], events: tuple[HypothesisEvent, ...]) -> None:
    """The events tell each hypothesis's whole story, and the hypotheses are where it ended:
    proposed open, every change backed by evidence, the last status the current one."""
    status: dict[str, HypothesisStatus] = {}
    for event in events:
        current = status.get(event.hypothesis_id)
        if event.from_status is not current:
            raise ValueError(
                f"event for {event.hypothesis_id} starts from {event.from_status}, "
                f"but the hypothesis was {current}"
            )
        if current is None and event.to_status is not HypothesisStatus.OPEN:
            raise ValueError(f"{event.hypothesis_id} must be proposed open")
        if current is not None and event.evidence is None:
            raise ValueError(f"the change of {event.hypothesis_id} cites no evidence")
        status[event.hypothesis_id] = event.to_status
    for hypothesis in hypotheses:
        if status.get(hypothesis.id) is not hypothesis.status:
            raise ValueError(
                f"{hypothesis.id} is {hypothesis.status}, but its events end at "
                f"{status.get(hypothesis.id)}"
            )
        if hypothesis.status is not HypothesisStatus.OPEN and not hypothesis.evidence:
            raise ValueError(f"{hypothesis.id} is {hypothesis.status} without evidence")
    unknown = set(status) - {h.id for h in hypotheses}
    if unknown:
        raise ValueError(f"events for unknown hypotheses: {sorted(unknown)}")
