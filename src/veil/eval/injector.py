"""Starts and stops flagd faults through overrides, and waits until flagd serves them.

Two flagd behaviours shape this module:

- Overrides live in a second flag source that wins over the demo's file. Stopping a fault
  writes the demo's definition back instead of removing it: when a flag disappears from
  the source that last defined it, flagd drops the flag altogether.
- flagd sees a ConfigMap change only after the kubelet syncs it (up to about a minute),
  so start and stop wait until flagd actually serves the expected variant.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from veil.eval.scenario import FlagFault
from veil.ports.flag_store import FlagDefinition, FlagStore


class InjectionError(RuntimeError):
    """A fault cannot be started or stopped."""


class Injector:
    def __init__(
        self,
        store: FlagStore,
        *,
        timeout_s: float = 180.0,
        poll_s: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._store = store
        self._timeout_s = timeout_s
        self._poll_s = poll_s
        self._clock = clock
        self._sleep = sleep

    def active_flags(self) -> set[str]:
        """Overridden flags whose default differs from the demo's."""
        base = self._store.base_flags()
        return {
            name
            for name, flag in self._store.overrides().items()
            if name not in base or flag.default_variant != base[name].default_variant
        }

    def start(self, fault: FlagFault) -> float:
        """Activate a fault; return the seconds flagd took to serve it."""
        definition = self._definition(fault.flag)
        if fault.variant not in definition.variants:
            raise InjectionError("the scenario names a variant the flag does not have")
        if self.active_flags() - {fault.flag}:
            raise InjectionError("another fault is active; run `veil-inject reset` first")
        overrides = self._store.overrides()
        overrides[fault.flag] = definition.with_default(fault.variant)
        self._store.write_overrides(overrides)
        return self._wait_for(fault.flag, fault.variant)

    def stop(self, fault: FlagFault) -> float:
        """Restore the flag to the demo's default; return the seconds flagd took."""
        definition = self._definition(fault.flag)
        overrides = self._store.overrides()
        overrides[fault.flag] = definition
        self._store.write_overrides(overrides)
        return self._wait_for(fault.flag, definition.default_variant)

    def reset(self) -> None:
        """Restore every overridden flag to the demo's default, without waiting."""
        base = self._store.base_flags()
        overrides = self._store.overrides()
        self._store.write_overrides({name: base[name] for name in overrides if name in base})

    def _definition(self, flag: str) -> FlagDefinition:
        base = self._store.base_flags()
        if flag not in base:
            raise InjectionError("the scenario names a flag the demo does not define")
        return base[flag]

    def _wait_for(self, flag: str, variant: str) -> float:
        start = self._clock()
        while True:
            if self._store.evaluate(flag) == variant:
                return self._clock() - start
            if self._clock() - start >= self._timeout_s:
                timeout = f"{self._timeout_s:.0f}s"
                raise InjectionError(f"flagd did not apply the change within {timeout}")
            self._sleep(self._poll_s)
