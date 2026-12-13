"""veil-inject CLI wiring; the injector is faked."""

from __future__ import annotations

from pathlib import Path

import pytest

from veil.eval.inject_cli import main
from veil.eval.injector import InjectionError
from veil.eval.scenario import FlagFault

SCENARIO = """\
id: sc-00beef
fault: {kind: flagd, flag: someFlag, variant: "on"}
oracle:
  faulty_component: payment
  fault_type: errors
  expected_mitigation: Roll back the payment service.
"""


class FakeInjector:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, FlagFault | None]] = []
        self.fail = fail

    def start(self, fault: FlagFault) -> float:
        if self.fail:
            raise InjectionError("another fault is active")
        self.calls.append(("start", fault))
        return 42.0

    def stop(self, fault: FlagFault) -> float:
        self.calls.append(("stop", fault))
        return 7.0

    def reset(self) -> None:
        self.calls.append(("reset", None))


@pytest.fixture
def scenarios(tmp_path: Path) -> Path:
    (tmp_path / "sc-00beef.yaml").write_text(SCENARIO, encoding="utf-8")
    return tmp_path


def run(argv: list[str], injector: FakeInjector) -> int:
    return main(argv, injector=injector)  # type: ignore[arg-type]


def test_start_and_stop_never_print_the_flag(
    scenarios: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    injector = FakeInjector()
    assert run(["--scenarios", str(scenarios), "start", "sc-00beef"], injector) == 0
    assert run(["--scenarios", str(scenarios), "stop", "sc-00beef"], injector) == 0
    assert [c[0] for c in injector.calls] == ["start", "stop"]
    out = capsys.readouterr().out
    assert "sc-00beef active" in out
    assert "someFlag" not in out
    assert '"on"' not in out


def test_reset(capsys: pytest.CaptureFixture[str]) -> None:
    injector = FakeInjector()
    assert run(["reset"], injector) == 0
    assert injector.calls == [("reset", None)]


def test_errors_exit_with_1(scenarios: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--scenarios", str(scenarios), "start", "sc-00beef"], FakeInjector(fail=True)) == 1
    assert run(["--scenarios", str(scenarios), "start", "sc-999999"], FakeInjector()) == 1
    assert "veil-inject:" in capsys.readouterr().err
