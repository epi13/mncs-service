"""Resident local Store/Index serving boundary.

This module owns transport and residency only. The typed Store records and
derived Index projection are supplied by callers; Commons remains the source
authority for pressure lifecycle and family meaning. The MNCS contract in
``src/svc/store_index_protocol.mncs`` is the semantic admission/freshness
contract exercised by ``tools/svc_test.py``.

The stdio loop is an explicit local adapter, not a hidden network daemon:
one process keeps the open Store/Index state, admits bounded requests, and
returns JSON only at the external inspection boundary.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from typing import TextIO

if __package__:
    from .native_protocol import NativeProtocol
else:
    from native_protocol import NativeProtocol


def _u64(value):
    return {"integer": {"value": value, "type": {"bits": 64, "signed": False}}}


def _flag(value):
    return {"boolean": {"value": value}}


@dataclass
class ServiceState:
    phase: str = "constructed"
    in_flight: int = 0
    max_in_flight: int = 8
    operation_count: int = 0


class ResidentQueryService:
    def __init__(self, index, *, max_in_flight: int = 8, source_authority: str, protocol=None):
        if max_in_flight <= 0:
            raise ValueError("max_in_flight must be positive")
        self.index = index
        self.source_authority = source_authority
        self.protocol = NativeProtocol() if protocol is None else protocol
        self._closed = False
        self.state = ServiceState(max_in_flight=max_in_flight)

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("service is closed")
        phase = self.state.phase
        if not self.protocol.call("may_start", [
            _flag(phase == "constructed"), _flag(phase == "stopped"), _u64(self.state.in_flight),
        ]):
            raise RuntimeError("service is already running")
        self.state.phase = "ready"

    def stop(self) -> None:
        if self._closed:
            return
        decision = self.protocol.call("shutdown_decision", [
            _u64(self.state.in_flight), _flag(True), _flag(self.state.phase == "stopped"),
        ])
        if decision == 1:
            self.state.phase = "draining"
            raise RuntimeError("service must drain admitted requests before stop")
        if decision == 2:
            return
        if decision != 0:
            raise RuntimeError("invalid native shutdown decision")
        self.state.phase = "stopped"

    def observe_store_generation(self, generation: int) -> None:
        self.index.observe_store_generation(generation)

    def _admit(self, limit: int | None) -> int:
        if self._closed:
            raise RuntimeError("service is closed")
        # The wire contract uses zero as the invalid-limit sentinel.
        reservation = self.protocol.call("reserve_relation", [
            _flag(self.state.phase == "ready"), _u64(self.state.in_flight),
            _u64(self.state.max_in_flight), _flag(limit is not None),
            _u64(0 if limit is None else max(0, limit)),
        ])
        decision = reservation["decision"]
        if decision == 1:
            raise RuntimeError("service is not ready")
        if decision == 2:
            raise RuntimeError("service overloaded")
        if decision == 3:
            raise ValueError("limit must be positive")
        if decision != 0:
            raise RuntimeError("invalid native admission decision")
        self.state.in_flight = reservation["in_flight"]
        return reservation["limit"]

    def query_relations(self, request: dict) -> dict:
        """Serve one bounded typed relation query as an external projection."""
        limit = self._admit(int(request["limit"]) if "limit" in request else None)
        try:
            target = bytes.fromhex(request["target_identity"])
            kind = request.get("kind")
            selector = ({"relation_type": bytes.fromhex(request["relation_type"])}
                        if "relation_type" in request else {})
            result = self.index.query_relations(target=target, kind=kind, **selector)
            projected = result.as_projection()
            projected["relations"] = projected["relations"][:limit]
            projected["source_authority"] = self.source_authority
            generations = [_u64(result.index_through_generation), _u64(result.store_generation)]
            freshness = self.protocol.call("freshness", generations)
            projected["freshness"] = ("complete", "stale", "future_invalid")[freshness]
            projected["complete"] = self.protocol.call("response_complete", [*generations, _u64(limit)])
            projected["operation_identity"] = hashlib.sha256(
                json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            projected["service_operation_count"] = self.state.operation_count + 1
            self.state.operation_count += 1
            return projected
        finally:
            self.state.in_flight = self.protocol.call("release", [_u64(self.state.in_flight)])

    def close(self) -> None:
        if not self._closed:
            self.stop()
            self.protocol.close()
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def handle(self, request: dict) -> dict:
        if request.get("operation") == "relations_for":
            return self.query_relations(request)
        if request.get("operation") == "status":
            return {
                "phase": self.state.phase,
                "in_flight": self.state.in_flight,
                "store_generation": self.index.store_generation,
                "index_through_generation": self.index.index_through_generation,
            }
        raise ValueError("unknown resident service operation")


def serve_stdio(service: ResidentQueryService, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    with service:
        service.start()
        for line in stdin:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
                response = service.handle(request)
            except Exception as error:  # external protocol boundary
                response = {"error": type(error).__name__, "message": str(error)}
            stdout.write(json.dumps(response, sort_keys=True) + "\n")
            stdout.flush()
