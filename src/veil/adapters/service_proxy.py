"""TelemetryReader over the API server's service proxy, with the agent's own credentials.

RBAC limits the agent to GETs on three services but not to paths, and some GET paths are
not harmless (Loki serves /flush and /ingester/shutdown). So the paths are constants here and
no method accepts one. HTTP is spoken directly rather than through ``kubectl get --raw``, which
hides the backend's error text: the agent needs it to correct its query.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from veil.adapters.kubectl_cluster_reader import DEFAULT_KUBECONFIG
from veil.domain.telemetry import TRACE_ID, Window
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.ports.cluster_reader import JsonObject

TIMEOUT_S = 10.0
MAX_BYTES = 5 * 1024 * 1024

_SERVICES = "/api/v1/namespaces/observability/services"
PROMETHEUS_RANGE = f"{_SERVICES}/kps-prometheus:9090/proxy/api/v1/query_range"
PROMETHEUS_INSTANT = f"{_SERVICES}/kps-prometheus:9090/proxy/api/v1/query"
LOKI_RANGE = f"{_SERVICES}/loki:3100/proxy/loki/api/v1/query_range"
TEMPO_SEARCH = f"{_SERVICES}/tempo:3200/proxy/api/search"
TEMPO_TRACE = f"{_SERVICES}/tempo:3200/proxy/api/v2/traces/"


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes


Transport = Callable[[str], Reply]


def _failure(kind: ToolErrorKind, message: str, *, retryable: bool | None = None) -> ToolFailure:
    return ToolFailure(ToolError.of(kind, message, retryable=retryable))


@dataclass(frozen=True)
class _Credentials:
    host: str
    port: int
    ca: str
    token: str


def load_credentials(kubeconfig: Path) -> _Credentials:
    """Server, CA and token of the kubeconfig written by ``make agent-access``."""
    try:
        config = yaml.safe_load(kubeconfig.read_text())
        cluster = config["clusters"][0]["cluster"]
        url = urllib.parse.urlsplit(cluster["server"])
        ca = base64.b64decode(cluster["certificate-authority-data"]).decode()
        token = config["users"][0]["user"]["token"]
        if url.scheme != "https" or not url.hostname or not token:
            raise ValueError("incomplete kubeconfig")
        return _Credentials(url.hostname, url.port or 443, ca, token)
    except (OSError, yaml.YAMLError, KeyError, IndexError, TypeError, ValueError) as exc:
        # The cause may quote the file, which holds the token: do not repeat it.
        raise _failure(
            ToolErrorKind.UNAUTHENTICATED,
            "cannot read the agent's credentials: run `make agent-access` to renew them",
        ) from exc


class HttpsTransport:
    """GETs to the API server with one deadline for the whole reply and a cap on its size."""

    def __init__(
        self, kubeconfig: Path, timeout_s: float = TIMEOUT_S, max_bytes: int = MAX_BYTES
    ) -> None:
        self._kubeconfig = kubeconfig
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes

    def __call__(self, target: str) -> Reply:
        # Read on every call, so a token renewed while the server runs is picked up.
        credentials = load_credentials(self._kubeconfig)
        connection = self._connect(credentials)
        deadline = time.monotonic() + self._timeout_s
        watchdog: threading.Timer | None = None
        try:
            connection.connect()
            sock = connection.sock
            # A socket timeout restarts with every packet, so a slow trickle of headers could
            # outlive it. The watchdog cuts the connection at the deadline whatever happens.
            watchdog = threading.Timer(self._remaining(deadline), _cut, [sock])
            watchdog.daemon = True
            watchdog.start()
            headers = {"Authorization": f"Bearer {credentials.token}", "Accept": "application/json"}
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
            body = bytearray()
            while True:
                chunk = response.read1(65536)
                self._remaining(deadline)  # a cut connection can look like the end of the body
                if not chunk:
                    return Reply(response.status, bytes(body))
                body += chunk
                if len(body) > self._max_bytes:
                    raise _failure(
                        ToolErrorKind.INVALID_INPUT,
                        f"the reply exceeds {self._max_bytes // 2**20} MB: aggregate, filter "
                        "or shorten the time range",
                    )
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, TimeoutError) or time.monotonic() >= deadline:
                raise _failure(
                    ToolErrorKind.TIMEOUT,
                    f"no complete reply in {self._timeout_s:g} s: narrow the query",
                ) from exc
            raise _failure(
                ToolErrorKind.BACKEND_ERROR, f"cannot reach the cluster: {type(exc).__name__}"
            ) from exc
        finally:
            if watchdog is not None:
                watchdog.cancel()
            connection.close()

    def _connect(self, credentials: _Credentials) -> http.client.HTTPConnection:
        context = ssl.create_default_context(cadata=credentials.ca)
        return http.client.HTTPSConnection(
            credentials.host, credentials.port, timeout=self._timeout_s, context=context
        )

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining


def _cut(sock: socket.socket) -> None:
    # The base class's shutdown: SSLSocket's own would drop the TLS state under the reader.
    with contextlib.suppress(OSError):
        socket.socket.shutdown(sock, socket.SHUT_RDWR)


def _error_text(body: bytes) -> str:
    """The message of a Prometheus error, a Kubernetes Status or a plain-text error."""
    text = body.decode(errors="replace").strip()
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(document, dict):
        return str(document.get("error") or document.get("message") or text)
    return text


def classify(reply: Reply) -> ToolError:
    """Map an HTTP error to a structured error."""
    text = _error_text(reply.body) or f"HTTP {reply.status}"
    if reply.status == 401:
        return ToolError.of(
            ToolErrorKind.UNAUTHENTICATED,
            "the agent's credentials are expired or invalid: run `make agent-access` to renew them",
        )
    kinds = {
        400: ToolErrorKind.INVALID_INPUT,
        403: ToolErrorKind.FORBIDDEN,
        404: ToolErrorKind.NOT_FOUND,
        408: ToolErrorKind.TIMEOUT,
        422: ToolErrorKind.INVALID_INPUT,  # Prometheus: the query parsed but cannot run
        504: ToolErrorKind.TIMEOUT,
    }
    kind = kinds.get(reply.status, ToolErrorKind.BACKEND_ERROR)
    lowered = text.lower()
    if kind is ToolErrorKind.BACKEND_ERROR and (
        "timed out" in lowered or "deadline exceeded" in lowered
    ):
        kind = ToolErrorKind.TIMEOUT
    return ToolError.of(kind, text)


class ServiceProxyTelemetry:
    def __init__(
        self, kubeconfig: Path = DEFAULT_KUBECONFIG, transport: Transport | None = None
    ) -> None:
        self._transport = transport or HttpsTransport(kubeconfig)

    def metrics_range(self, promql: str, window: Window) -> JsonObject:
        return self._data(
            PROMETHEUS_RANGE,
            query=promql,
            start=window.start.timestamp(),
            end=window.end.timestamp(),
            step=window.step,
            timeout=f"{TIMEOUT_S:g}s",
        )

    def metrics_instant(self, promql: str, at: datetime) -> JsonObject:
        return self._data(
            PROMETHEUS_INSTANT, query=promql, time=at.timestamp(), timeout=f"{TIMEOUT_S:g}s"
        )

    def logs_range(self, logql: str, window: Window, limit: int) -> JsonObject:
        return self._data(
            LOKI_RANGE,
            query=logql,
            start=window.start.isoformat(),
            end=window.end.isoformat(),
            step=window.step,
            limit=limit,
            direction="backward",
        )

    def search_traces(self, traceql: str, window: Window, limit: int) -> list[JsonObject]:
        document = self._get(
            TEMPO_SEARCH,
            q=traceql,
            start=int(window.start.timestamp()),
            end=int(window.end.timestamp()),
            limit=limit,
        )
        return list(document.get("traces") or [])

    def trace(self, trace_id: str) -> JsonObject:
        # Checked here too: this is the only value that becomes part of a path.
        if not re.fullmatch(TRACE_ID, trace_id):
            raise _failure(ToolErrorKind.INVALID_INPUT, "trace_id must be 1 to 32 hex digits")
        return dict(self._get(TEMPO_TRACE + trace_id).get("trace") or {})

    def _data(self, path: str, **params: str | float) -> JsonObject:
        data = self._get(path, **params).get("data")
        if not isinstance(data, dict):
            raise _failure(ToolErrorKind.BACKEND_ERROR, "unexpected reply from the backend")
        return data

    def _get(self, path: str, **params: str | float) -> JsonObject:
        query = urllib.parse.urlencode(params)
        reply = self._transport(f"{path}?{query}" if query else path)
        if reply.status != 200:
            raise ToolFailure(classify(reply))
        try:
            document: Any = json.loads(reply.body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _failure(ToolErrorKind.BACKEND_ERROR, "the backend did not reply JSON") from exc
        if not isinstance(document, dict):
            raise _failure(ToolErrorKind.BACKEND_ERROR, "unexpected reply from the backend")
        return document
