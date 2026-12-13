"""Scenario schema and loading, plus validation of every scenario in the repo."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from veil.eval.scenario import FaultType, ScenarioError, load_scenario, load_scenarios

REPO_SCENARIOS = Path(__file__).parents[3] / "eval" / "scenarios"

VALID = """\
id: sc-1a2b3c
fault:
  kind: flagd
  flag: someFlag
  variant: "on"
oracle:
  faulty_component: payment
  fault_type: errors
  expected_mitigation: Roll back the payment service to the last good version.
"""


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_loads_a_valid_scenario(tmp_path: Path) -> None:
    scenario = load_scenario(write(tmp_path, "sc-1a2b3c", VALID))
    assert scenario.fault.flag == "someFlag"
    assert scenario.fault.variant == "on"
    assert scenario.oracle.fault_type is FaultType.ERRORS


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("id: sc-1a2b3c", "id: payment-failure"),  # ids must be opaque
        ("fault_type: errors", "fault_type: gremlins"),
        ("faulty_component: payment", "faulty_component: Payment Service"),
        ('  variant: "on"', '  variant: "on"\n  extra: 1'),
        ("expected_mitigation: Roll back", "expected_mitigation: x\n  #"),
    ],
)
def test_rejects_invalid_fields(tmp_path: Path, old: str, new: str) -> None:
    assert old in VALID
    path = write(tmp_path, "sc-1a2b3c", VALID.replace(old, new))
    with pytest.raises(ValidationError):
        load_scenario(path)


def test_id_must_match_the_file_name(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError, match="does not match"):
        load_scenario(write(tmp_path, "sc-ffffff", VALID))


def test_unreadable_file_is_a_scenario_error(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError):
        load_scenario(tmp_path / "sc-000000.yaml")


def test_loads_a_directory_keyed_by_id(tmp_path: Path) -> None:
    write(tmp_path, "sc-1a2b3c", VALID)
    assert list(load_scenarios(tmp_path)) == ["sc-1a2b3c"]


def test_every_repo_scenario_is_valid() -> None:
    """Oracle files are validated by the schema in CI."""
    if not REPO_SCENARIOS.is_dir():
        pytest.skip("no scenarios yet")
    load_scenarios(REPO_SCENARIOS)
