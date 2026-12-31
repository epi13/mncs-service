"""Focused resident serving obligations using the Index projection contract."""

import sys
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1]
INDEX_RUNNER = SERVICE.parent / "mncs-index" / "runner"
sys.path.insert(0, str(INDEX_RUNNER))
sys.path.insert(0, str(SERVICE / "tools"))

from mncs_index.store_feed import DerivedStoreIndex, StoreCommit, StoreFeed, StoreRelation  # noqa: E402
from native_protocol import NativeProtocol  # noqa: E402
from resident_service import ResidentQueryService  # noqa: E402


def _fixture():
    source = bytes.fromhex("000000000000000000000001")
    target = bytes.fromhex("000000000000000000000002")
    raw = bytearray(80)
    raw[:8] = b"MR\x01\x00" + bytes([2, 0, 0, 0])
    raw[8:20] = source
    raw[20:32] = target
    raw[32:40] = (7).to_bytes(8, "big")
    raw[40:72] = bytes([9]) * 32
    relation = StoreRelation.decode(bytes(raw))
    feed = bytearray(56)
    feed[:4] = b"MC\x01\x00"
    feed[4:12] = (7).to_bytes(8, "big")
    feed[16:20] = (1).to_bytes(4, "big")
    feed[24:56] = bytes([7]) * 32
    return source, target, StoreCommit(StoreFeed.decode(bytes(feed)), (relation,))


def test_resident_query_exposes_authority_generation_and_result_identity():
    _source, target, commit = _fixture()
    index = DerivedStoreIndex.rebuild([commit])
    service = ResidentQueryService(
        index,
        source_authority="Commons pressure lifecycle and family semantics",
    )
    service.start()
    result = service.handle({
        "operation": "relations_for",
        "target_identity": target.hex(),
        "kind": 2,
        "limit": 8,
    })
    assert result["complete"] is True
    assert result["store_generation"] == 7
    assert result["index_through_generation"] == 7
    assert result["source_authority"].startswith("Commons")
    assert len(result["result_identity"]) == 64
    with pytest.raises(ValueError, match="legacy kind"):
        service.query_relations({"target_identity": target.hex(), "kind": 2,
                                 "relation_type": "01" * 32})
    assert service.state.in_flight == 0
    service.close()


def test_restart_reproduces_generation_aware_result():
    _source, target, commit = _fixture()
    index = DerivedStoreIndex.rebuild([commit])
    service = ResidentQueryService(index, source_authority="Commons")
    service.start()
    first = service.handle({"operation": "relations_for", "target_identity": target.hex()})
    service.stop()
    service.start()
    second = service.handle({"operation": "relations_for", "target_identity": target.hex()})
    assert first["result_identity"] == second["result_identity"]
    assert second["index_through_generation"] == 7
    service.close()


def test_resident_service_reports_stale_index_without_fabricating_completeness():
    _source, target, commit = _fixture()
    index = DerivedStoreIndex.rebuild([commit])
    index.observe_store_generation(8)
    service = ResidentQueryService(index, source_authority="Commons")
    service.start()
    result = service.handle({"operation": "relations_for", "target_identity": target.hex()})
    assert result["freshness"] == "stale"
    assert result["complete"] is False
    service.close()


def test_native_protocol_drives_resident_admission_and_freshness():
    _source, target, commit = _fixture()
    index = DerivedStoreIndex.rebuild([commit])
    protocol = NativeProtocol()
    service = ResidentQueryService(
        index,
        source_authority="Commons",
        protocol=protocol,
    )
    try:
        service.start()
        result = service.handle({"operation": "relations_for", "target_identity": target.hex()})
        assert result["complete"] is True
        assert result["freshness"] == "complete"
    finally:
        service.close()


def test_default_protocol_releases_errors_and_refuses_work_during_drain():
    _, target, commit = _fixture()
    service = ResidentQueryService(DerivedStoreIndex.rebuild([commit]), source_authority="Commons",
                                   max_in_flight=1)
    with service:
        assert isinstance(service.protocol, NativeProtocol)
        service.start()
        with pytest.raises(ValueError, match="positive"):
            service.query_relations({"limit": -1})
        with pytest.raises(ValueError):
            service.query_relations({"target_identity": "invalid"})
        assert service.state.in_flight == 0
        service._admit(1)
        with pytest.raises(RuntimeError, match="overloaded"):
            service.query_relations({"target_identity": target.hex()})
        with pytest.raises(RuntimeError, match="drain"):
            service.stop()
        assert service.state.phase == "draining"
        service.state.in_flight = 0
    assert service.protocol.closed
    service.close()
    with pytest.raises(RuntimeError, match="closed"):
        service.start()


def test_relation_limit_distinguishes_omission_from_zero():
    from unittest.mock import Mock

    index = Mock()
    result = index.query_relations.return_value
    result.index_through_generation = result.store_generation = 7
    result.as_projection.side_effect = lambda: {"relations": list(range(40))}
    with ResidentQueryService(index, source_authority="Commons") as service:
        service.start()
        request = {"target_identity": "01" * 12}
        with pytest.raises(ValueError, match="positive"):
            service.query_relations({**request, "limit": 0})
        index.query_relations.assert_not_called()
        assert service.query_relations(request)["relations"] == list(range(32))
        assert service.query_relations({**request, "limit": 39})["relations"] == list(range(39))
        assert service.state.in_flight == 0


def test_relation_reservation_preserves_error_precedence_and_slot_count():
    from resident_service import _flag, _u64

    protocol = NativeProtocol()
    try:
        maximum = 2**64 - 1
        for ready, used, capacity, supplied, value, decision, after in [
            (False, 1, 1, True, 0, 1, 1),
            (True, 1, 1, True, 0, 3, 1),
            (True, maximum, maximum, False, 0, 2, maximum),
            (True, maximum - 1, maximum, True, 4, 0, maximum),
            (True, 0, 1, False, 0, 0, 1),
        ]:
            result = protocol.call("reserve_relation", [
                _flag(ready), _u64(used), _u64(capacity), _flag(supplied), _u64(value),
            ])
            assert result == {"decision": decision, "limit": value if supplied else 32,
                              "in_flight": after}
    finally:
        protocol.close()
