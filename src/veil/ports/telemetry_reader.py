"""Read-only access to the telemetry stores, as raw JSON documents.

There is one method per query the tools need and none that takes a path: the backends also
serve status, discovery and admin endpoints that the agent must not reach.
Every method raises ToolFailure with a structured error.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from veil.domain.telemetry import Window
from veil.ports.cluster_reader import JsonObject


class MetricsReader(Protocol):
    def metrics_range(self, promql: str, window: Window) -> JsonObject:
        """Prometheus' ``data`` object (resultType, result), one point every window.step."""
        ...

    def metrics_instant(self, promql: str, at: datetime) -> JsonObject: ...


class LogsReader(Protocol):
    def logs_range(self, logql: str, window: Window, limit: int) -> JsonObject:
        """Loki's ``data`` object: streams, newest first, or a matrix for metric queries."""
        ...


class TracesReader(Protocol):
    def search_traces(self, traceql: str, window: Window, limit: int) -> list[JsonObject]: ...

    def trace(self, trace_id: str) -> JsonObject:
        """The trace in OTLP JSON (resourceSpans); empty if it does not exist."""
        ...


class TelemetryReader(MetricsReader, LogsReader, TracesReader, Protocol):
    """The three stores behind one adapter."""
