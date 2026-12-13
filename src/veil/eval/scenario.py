"""Fault-injection scenarios and their oracles.

A scenario lives in ``eval/scenarios/<id>.yaml``. Its id is opaque (``sc-`` plus six hex
digits): ids appear in run logs and reports, so they must not reveal the fault.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

SCENARIO_ID_PATTERN = r"^sc-[0-9a-f]{6}$"


class FaultType(StrEnum):
    """What kind of failure the oracle expects the agent to name."""

    ERRORS = "errors"
    LATENCY = "latency"
    CPU_SATURATION = "cpu_saturation"
    MEMORY_LEAK = "memory_leak"
    QUEUE_BACKLOG = "queue_backlog"
    UNAVAILABLE = "unavailable"
    PROBE_FAILURE = "probe_failure"


class FlagFault(BaseModel):
    """A fault injected by switching one flagd feature flag to a non-default variant."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["flagd"] = "flagd"
    flag: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]*$")
    variant: str = Field(min_length=1)


class Oracle(BaseModel):
    """The ground truth an investigation is graded against."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    faulty_component: str = Field(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
    fault_type: FaultType
    expected_mitigation: str = Field(min_length=10)


class Scenario(BaseModel):
    """One reproducible incident: how to cause it and what the right diagnosis is."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=SCENARIO_ID_PATTERN)
    fault: FlagFault
    oracle: Oracle


class ScenarioError(ValueError):
    """A scenario file is missing, malformed or inconsistent."""


def load_scenario(path: Path) -> Scenario:
    """Load and validate one scenario file; its id must match the file name."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ScenarioError(f"cannot read {path}: {exc}") from exc
    scenario = Scenario.model_validate(raw)
    if scenario.id != path.stem:
        raise ScenarioError(f"{path}: id {scenario.id!r} does not match the file name")
    return scenario


def load_scenarios(directory: Path) -> dict[str, Scenario]:
    """Load every ``*.yaml`` scenario in a directory, keyed by id."""
    return {s.id: s for s in (load_scenario(p) for p in sorted(directory.glob("*.yaml")))}
