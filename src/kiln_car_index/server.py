from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from typing import Any
from urllib.parse import urlparse

from kiln_car_index.batts_spall_revoker.contracts import HalfOpenIntervalError
from kiln_car_index.car_gen_controller.contracts import EpochControllerError
from kiln_car_index.car_slot_retriever.contracts import RetrieverQueryError
from kiln_car_index.firing_zone_inv_idx.contracts import FiringZoneIndexError
from kiln_car_index.kiln_delta_ingestor.contracts import KilnDeltaError
from kiln_car_index.kiln_eval_harness.contracts import EvalHarnessError
from kiln_car_index.kiln_orchestrator import KilnCarOrchestrator
from kiln_car_index.kiln_yield_ranker.contracts import KilnYieldError
from kiln_car_index.tunnel_audit_store.contracts import AuditStoreError

ROUTE_CATALOG = [
    {"method": "GET", "path": "/healthz", "description": "Service health check"},
    {"method": "GET", "path": "/routes", "description": "Registered API routes"},
    {"method": "POST", "path": "/api/kiln/ingest", "description": "Ingest and merge kiln delta events"},
    {"method": "POST", "path": "/api/kiln/publish", "description": "Publish double-buffered index epoch"},
    {"method": "POST", "path": "/api/kiln/revoke", "description": "Register half-open batts spall revoke"},
    {"method": "POST", "path": "/api/kiln/rollback", "description": "Rollback to target epoch snapshot"},
    {"method": "POST", "path": "/api/kiln/search", "description": "Two-channel RRF search and yield ranking"},
    {"method": "GET", "path": "/api/epoch/state", "description": "Active epoch and buffer state"},
    {"method": "POST", "path": "/api/eval/harness", "description": "Offline Recall/MRR/NDCG evaluation"},
    {"method": "GET", "path": "/api/audit/chain", "description": "Verify and inspect SHA-256 audit chain"},
]

_CLIENT_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    KilnDeltaError,
    HalfOpenIntervalError,
    RetrieverQueryError,
    FiringZoneIndexError,
    KilnYieldError,
    EpochControllerError,
    AuditStoreError,
    EvalHarnessError,
)


def create_request_handler(orchestrator: KilnCarOrchestrator) -> type[BaseHTTPRequestHandler]:
    class KilnRequestHandler(BaseHTTPRequestHandler):
        server_version = "KilnCarIndexHTTP/0.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                raise ValueError("Missing Content-Length header")
            try:
                content_len = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if content_len <= 0 or content_len > 10 * 1024 * 1024:
                raise ValueError("Request body must be non-empty and <= 10MB")
            raw_bytes = self.rfile.read(content_len)
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Malformed JSON body: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("Request body must be a JSON object")
            return parsed

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/healthz":
                state = orchestrator.get_epoch_state()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "kiln_car_index",
                        "current_epoch": state["current_epoch"],
                        "active_buffer": state["active_buffer"],
                    },
                )
                return
            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
                return
            if path == "/api/epoch/state":
                self._send_json(HTTPStatus.OK, orchestrator.get_epoch_state())
                return
            if path == "/api/audit/chain":
                self._send_json(HTTPStatus.OK, orchestrator.get_audit_chain())
                return
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "UNKNOWN_ROUTE", "detail": f"Unsupported GET route '{path}'"},
            )

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/kiln/ingest":
                    result = orchestrator.ingest_delta_events(
                        raw_events=body.get("events"),
                        merge_with_active=bool(body.get("merge_with_active", True)),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/kiln/publish":
                    if "expected_epoch" not in body:
                        raise ValueError("expected_epoch is required")
                    result = orchestrator.publish_events(
                        expected_epoch=body["expected_epoch"],
                        raw_events=body.get("events"),
                        operator=str(body.get("operator", "scheduler")),
                        note=str(body.get("note", "api_publish")),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/kiln/revoke":
                    result = orchestrator.register_batts_revoke(body)
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/kiln/rollback":
                    if "expected_epoch" not in body or "target_epoch" not in body:
                        raise ValueError("expected_epoch and target_epoch are required")
                    result = orchestrator.rollback_epoch(
                        expected_epoch=body["expected_epoch"],
                        target_epoch=body["target_epoch"],
                        reason=str(body.get("reason", "batts_spall_rollback")),
                        operator=str(body.get("operator", "scheduler")),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/kiln/search":
                    result = orchestrator.search_cars(body)
                    self._send_json(HTTPStatus.OK, result)
                    return
                if path == "/api/eval/harness":
                    if "cases" not in body:
                        raise ValueError("cases list is required")
                    k_val = body.get("k")
                    if k_val is not None and (isinstance(k_val, bool) or not isinstance(k_val, int)):
                        raise ValueError("k must be an integer when provided")
                    result = orchestrator.evaluate_harness(cases=body["cases"], k=k_val)
                    self._send_json(HTTPStatus.OK, result)
                    return
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "UNKNOWN_ROUTE", "detail": f"Unsupported POST route '{path}'"},
                )
            except _CLIENT_ERRORS as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": type(exc).__name__, "detail": str(exc)},
                )

    return KilnRequestHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    orchestrator: KilnCarOrchestrator | None = None,
) -> tuple[ThreadingHTTPServer, KilnCarOrchestrator]:
    orch = orchestrator or KilnCarOrchestrator()
    handler_cls = create_request_handler(orch)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    return httpd, orch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kiln_car_index.server", description="Kiln Car Index HTTP server")
    parser.add_argument("--host", default=os.environ.get("KILN_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KILN_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("KILN_DB_PATH"))
    args = parser.parse_args(argv)

    orch = KilnCarOrchestrator(db_path=args.db_path)
    httpd, _ = create_server(host=args.host, port=args.port, orchestrator=orch)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        orch.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
