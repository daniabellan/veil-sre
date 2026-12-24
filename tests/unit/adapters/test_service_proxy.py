"""ServiceProxyTelemetry: fixed paths, classified errors, one deadline and a size cap."""

from __future__ import annotations

import base64
import http.client
import json
import ssl
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from veil.adapters import service_proxy
from veil.adapters.service_proxy import HttpsTransport, Reply, ServiceProxyTelemetry, classify
from veil.domain.telemetry import Window
from veil.domain.tool_errors import ToolErrorKind, ToolFailure

END = datetime(2026, 1, 1, 12, tzinfo=UTC)
WINDOW = Window(start=END - timedelta(minutes=30), end=END)
TOKEN = "fake-token-for-tests"
SERVICES = "/api/v1/namespaces/observability/services"


class FakeTransport:
    def __init__(self, document: Any = None, status: int = 200) -> None:
        self.reply = Reply(status, json.dumps(document or {"data": {}}).encode())
        self.targets: list[str] = []

    def __call__(self, target: str) -> Reply:
        self.targets.append(target)
        return self.reply


def test_only_the_five_query_paths_are_ever_requested() -> None:
    transport = FakeTransport()
    telemetry = ServiceProxyTelemetry(transport=transport)
    nasty = "../../../flush?x=/ingester/shutdown#"
    telemetry.metrics_range(nasty, WINDOW)
    telemetry.metrics_instant(nasty, END)
    telemetry.logs_range(nasty, WINDOW, 10)
    telemetry.search_traces(nasty, WINDOW, 10)
    telemetry.trace("ab12")
    assert [urllib.parse.urlsplit(t).path for t in transport.targets] == [
        f"{SERVICES}/kps-prometheus:9090/proxy/api/v1/query_range",
        f"{SERVICES}/kps-prometheus:9090/proxy/api/v1/query",
        f"{SERVICES}/loki:3100/proxy/loki/api/v1/query_range",
        f"{SERVICES}/tempo:3200/proxy/api/search",
        f"{SERVICES}/tempo:3200/proxy/api/v2/traces/ab12",
    ]


@pytest.mark.parametrize("trace_id", ["../../flush", "ab/../..", "", "a" * 33, "ab\n", "zz"])
def test_a_trace_id_cannot_change_the_path(trace_id: str) -> None:
    transport = FakeTransport()
    with pytest.raises(ToolFailure) as caught:
        ServiceProxyTelemetry(transport=transport).trace(trace_id)
    assert caught.value.error.kind is ToolErrorKind.INVALID_INPUT
    assert transport.targets == []


@pytest.mark.parametrize(
    ("status", "body", "kind", "text"),
    [
        (400, '{"status":"error","error":"parse error: x"}', "invalid_input", "parse error: x"),
        (400, "parse error at line 1", "invalid_input", "parse error at line 1"),
        (422, '{"error":"too many samples"}', "invalid_input", "too many samples"),
        (401, '{"message":"Unauthorized"}', "unauthenticated", "make agent-access"),
        (403, '{"kind":"Status","message":"forbidden: x"}', "forbidden", "forbidden: x"),
        (404, "", "not_found", "HTTP 404"),
        (503, '{"error":"query timed out in expression"}', "timeout", "timed out"),
        (503, '{"message":"no endpoints available"}', "backend_error", "no endpoints"),
        (504, "", "timeout", "HTTP 504"),
    ],
)
def test_http_errors_are_classified(status: int, body: str, kind: str, text: str) -> None:
    error = classify(Reply(status, body.encode()))
    assert error.kind is ToolErrorKind(kind)
    assert text in error.message
    assert error.retryable is (kind in {"timeout", "backend_error"})


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"data": null}', b"\xff"])
def test_unexpected_replies_are_backend_errors(body: bytes) -> None:
    telemetry = ServiceProxyTelemetry(transport=lambda _target: Reply(200, body))
    with pytest.raises(ToolFailure) as caught:
        telemetry.metrics_instant("up", END)
    assert caught.value.error.kind is ToolErrorKind.BACKEND_ERROR


class _PlainTransport(HttpsTransport):
    """The real transport, minus TLS: the test server speaks plain HTTP."""

    def _connect(self, credentials: Any) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(
            credentials.host, credentials.port, timeout=self._timeout_s
        )


def _kubeconfig(path: Path, server: str, ca_pem: bytes = b"fake CA") -> Path:
    ca = base64.b64encode(ca_pem).decode()
    path.write_text(
        json.dumps(
            {
                "clusters": [{"cluster": {"server": server, "certificate-authority-data": ca}}],
                "users": [{"user": {"token": TOKEN}}],
            }
        )
    )
    return path


Serve = Callable[[Callable[[BaseHTTPRequestHandler], None]], Path]


@pytest.fixture
def serve(tmp_path: Path) -> Iterator[Serve]:
    servers: list[ThreadingHTTPServer] = []

    def start(respond: Callable[[BaseHTTPRequestHandler], None]) -> Path:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                respond(self)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return _kubeconfig(tmp_path / "agent", f"https://127.0.0.1:{server.server_port}")

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_requests_carry_the_agent_token(serve: Serve) -> None:
    seen: list[str | None] = []

    def respond(handler: BaseHTTPRequestHandler) -> None:
        seen.append(handler.headers["Authorization"])
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"ok")

    assert _PlainTransport(serve(respond))("/x") == Reply(200, b"ok")
    assert seen == [f"Bearer {TOKEN}"]


def test_a_reply_that_drips_forever_hits_the_deadline(serve: Serve) -> None:
    def respond(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.end_headers()
        try:
            for _ in range(100):  # each byte arrives well within a per-read timeout
                handler.wfile.write(b".")
                handler.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass

    started = time.monotonic()
    with pytest.raises(ToolFailure) as caught:
        _PlainTransport(serve(respond), timeout_s=0.3)("/x")
    assert caught.value.error.kind is ToolErrorKind.TIMEOUT
    assert time.monotonic() - started < 2


def test_headers_that_drip_forever_hit_the_deadline(serve: Serve) -> None:
    def respond(handler: BaseHTTPRequestHandler) -> None:
        try:
            handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
            for i in range(60):
                handler.wfile.write(f"X-{i}: y\r\n".encode())
                handler.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass

    started = time.monotonic()
    with pytest.raises(ToolFailure) as caught:
        _PlainTransport(serve(respond), timeout_s=0.3)("/x")
    assert caught.value.error.kind is ToolErrorKind.TIMEOUT
    assert time.monotonic() - started < 1


def test_oversized_replies_are_cut_off(serve: Serve) -> None:
    def respond(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"x" * 5000)

    with pytest.raises(ToolFailure) as caught:
        _PlainTransport(serve(respond), max_bytes=1000)("/x")
    assert caught.value.error.kind is ToolErrorKind.INVALID_INPUT


def test_an_unreachable_cluster_is_a_backend_error(tmp_path: Path) -> None:
    kubeconfig = _kubeconfig(tmp_path / "agent", "https://127.0.0.1:1")
    with pytest.raises(ToolFailure) as caught:
        _PlainTransport(kubeconfig)("/x")
    assert caught.value.error.kind is ToolErrorKind.BACKEND_ERROR


@pytest.mark.parametrize("text", [f"token: {TOKEN}: [", "{}", f'users: "{TOKEN}"'])
def test_bad_credentials_never_quote_the_file(tmp_path: Path, text: str) -> None:
    kubeconfig = tmp_path / "agent"
    kubeconfig.write_text(text)
    with pytest.raises(ToolFailure) as caught:
        HttpsTransport(kubeconfig)("/x")
    assert caught.value.error.kind is ToolErrorKind.UNAUTHENTICATED
    assert TOKEN not in caught.value.error.message


def test_the_token_is_never_sent_without_tls(tmp_path: Path) -> None:
    with pytest.raises(ToolFailure):
        service_proxy.load_credentials(_kubeconfig(tmp_path / "agent", "http://127.0.0.1:1"))


def _self_signed(directory: Path, name: str) -> tuple[Path, Path]:
    """A throwaway certificate for 127.0.0.1 and its key, made with the openssl CLI."""
    cert, key = directory / f"{name}.crt", directory / f"{name}.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-days", "1", "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return cert, key


@pytest.mark.parametrize(("trusted", "drip"), [(True, False), (True, True), (False, False)])
def test_only_a_server_with_the_kubeconfigs_ca_gets_the_token(
    tmp_path: Path, trusted: bool, drip: bool
) -> None:
    cert, key = _self_signed(tmp_path, "server")
    other, _ = _self_signed(tmp_path, "other")
    requests: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.headers["Authorization"])
            try:
                self.wfile.write(b"HTTP/1.0 200 OK\r\n")
                for _ in range(60 if drip else 0):
                    self.wfile.write(b"X: y\r\n")
                    time.sleep(0.05)
                self.wfile.write(b"\r\nok")
            except OSError:
                pass

        def log_message(self, format: str, *args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            pass  # the refused handshake

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = Server(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ca = cert if trusted else other
    kubeconfig = _kubeconfig(
        tmp_path / "agent", f"https://127.0.0.1:{server.server_port}", ca.read_bytes()
    )
    transport = HttpsTransport(kubeconfig, timeout_s=0.5)
    started = time.monotonic()
    try:
        if trusted and not drip:
            assert transport("/x") == Reply(200, b"ok")
        else:
            with pytest.raises(ToolFailure) as caught:
                transport("/x")
            expected = ToolErrorKind.TIMEOUT if drip else ToolErrorKind.BACKEND_ERROR
            assert caught.value.error.kind is expected
            assert time.monotonic() - started < 1.5
    finally:
        server.shutdown()
        server.server_close()
    assert requests == ([f"Bearer {TOKEN}"] if trusted else [])
