"""Injector logic against an in-memory flag store that mimics flagd's precedence."""

from __future__ import annotations

import pytest

from veil.eval.injector import InjectionError, Injector
from veil.eval.scenario import FlagFault
from veil.ports.flag_store import FlagDefinition


def flag(default: str = "off") -> FlagDefinition:
    return FlagDefinition.model_validate(
        {
            "state": "ENABLED",
            "variants": {"on": True, "off": False},
            "defaultVariant": default,
            "description": "kept as is",
        }
    )


class FakeStore:
    def __init__(self, lag_polls: int = 0) -> None:
        self.base = {"alpha": flag(), "beta": flag()}
        self.over: dict[str, FlagDefinition] = {}
        self.served = dict(self.base)
        self.lag_polls = lag_polls
        self._pending = 0

    def base_flags(self) -> dict[str, FlagDefinition]:
        return dict(self.base)

    def overrides(self) -> dict[str, FlagDefinition]:
        return dict(self.over)

    def write_overrides(self, flags: dict[str, FlagDefinition]) -> None:
        self.over = dict(flags)
        self._pending = self.lag_polls

    def evaluate(self, name: str) -> str | None:
        if self._pending:
            self._pending -= 1
            return self.served[name].default_variant
        self.served = {**self.base, **self.over}
        return self.served[name].default_variant


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make(store: FakeStore, timeout_s: float = 60.0) -> tuple[Injector, FakeClock]:
    clock = FakeClock()
    injector = Injector(store, timeout_s=timeout_s, poll_s=3, clock=clock, sleep=clock.sleep)
    return injector, clock


def test_start_overrides_the_default_and_waits_for_flagd() -> None:
    store = FakeStore(lag_polls=2)
    injector, _ = make(store)
    assert injector.start(FlagFault(flag="alpha", variant="on")) == 6
    assert store.over["alpha"].default_variant == "on"
    assert store.over["alpha"].model_extra == {"description": "kept as is"}
    assert injector.active_flags() == {"alpha"}


def test_stop_writes_the_demo_definition_back_instead_of_removing_it() -> None:
    store = FakeStore()
    injector, _ = make(store)
    fault = FlagFault(flag="alpha", variant="on")
    injector.start(fault)
    injector.stop(fault)
    assert store.over == {"alpha": store.base["alpha"]}
    assert injector.active_flags() == set()


def test_refuses_a_second_fault() -> None:
    store = FakeStore()
    injector, _ = make(store)
    injector.start(FlagFault(flag="alpha", variant="on"))
    with pytest.raises(InjectionError, match="another fault"):
        injector.start(FlagFault(flag="beta", variant="on"))


def test_restarting_the_same_fault_is_allowed() -> None:
    store = FakeStore()
    injector, _ = make(store)
    injector.start(FlagFault(flag="alpha", variant="on"))
    injector.start(FlagFault(flag="alpha", variant="on"))
    assert injector.active_flags() == {"alpha"}


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        (FlagFault(flag="gamma", variant="on"), "does not define"),
        (FlagFault(flag="alpha", variant="maybe"), "does not have"),
    ],
)
def test_rejects_unknown_flags_and_variants(fault: FlagFault, message: str) -> None:
    store = FakeStore()
    injector, _ = make(store)
    with pytest.raises(InjectionError, match=message):
        injector.start(fault)
    assert store.over == {}


def test_times_out_when_flagd_never_applies_the_change() -> None:
    store = FakeStore(lag_polls=1000)
    injector, _ = make(store, timeout_s=30)
    with pytest.raises(InjectionError, match="within 30s"):
        injector.start(FlagFault(flag="alpha", variant="on"))


def test_reset_restores_every_override() -> None:
    store = FakeStore()
    injector, _ = make(store)
    injector.start(FlagFault(flag="alpha", variant="on"))
    injector.reset()
    assert store.over == {"alpha": store.base["alpha"]}
