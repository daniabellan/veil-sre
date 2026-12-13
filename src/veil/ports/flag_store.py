"""Port to the feature-flag configuration the fault injector drives (flagd)."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class FlagDefinition(BaseModel):
    """One flag in flagd's file format. Unknown keys (targeting, metadata) are kept."""

    model_config = ConfigDict(extra="allow", frozen=True, populate_by_name=True)

    state: Literal["ENABLED", "DISABLED"]
    variants: dict[str, JsonValue]
    default_variant: str = Field(alias="defaultVariant")

    def with_default(self, variant: str) -> FlagDefinition:
        return self.model_copy(update={"default_variant": variant})

    def to_json(self) -> dict[str, JsonValue]:
        dumped: dict[str, JsonValue] = self.model_dump(mode="json", by_alias=True)
        return dumped


class FlagStore(Protocol):
    """Reads the demo's flags and reads/writes the overrides that take precedence."""

    def base_flags(self) -> dict[str, FlagDefinition]:
        """Flags as the demo ships them."""
        ...

    def overrides(self) -> dict[str, FlagDefinition]:
        """Flags currently overridden by the injector."""
        ...

    def write_overrides(self, flags: dict[str, FlagDefinition]) -> None:
        """Replace the whole set of overrides."""
        ...

    def evaluate(self, flag: str) -> str | None:
        """The variant flagd serves now, or None if it cannot be evaluated."""
        ...
