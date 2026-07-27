from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from signaldart.dart_client import (
    DartClient,
    DartResponseError,
    DartTemporaryError,
    FixtureCollector,
    RawApiResponse,
)


class FakeResponse:
    def __init__(self, payload: object, *, content: bytes | None = None, error: Exception | None = None) -> None:
        self._payload = payload
        self.content = content if content is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._error = error

    def raise_for_status(self) -> None:
        if self._error:
            raise self._error

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, queued: list[FakeResponse]) -> None:
        self.queued = queued
        self.calls: list[object] = []

    def get(self, endpoint: str, *, params: dict[str, str], timeout: int) -> FakeResponse:
        self.calls.append(type("Call", (), {"endpoint": endpoint, "params": params, "timeout": timeout})())
        return self.queued.pop(0)


def test_disclosure_collection_uses_all_reports_pagination_and_target_filter() -> None:
    fake_session = FakeSession(
        [
            FakeResponse(
                {
                    "status": "000",
                    "total_page": "2",
                    "list": [
                        {"rcept_no": "20260101000001", "report_nm": "전환사채권발행결정"},
                        {"rcept_no": "20260101000002", "report_nm": "사업보고서"},
                    ],
                }
            ),
            FakeResponse(
                {
                    "status": "000",
                    "total_page": "2",
                    "list": [
                        {"rcept_no": "20260101000001", "report_nm": "전환사채권발행결정"},
                        {"rcept_no": "20260102000003", "report_nm": "[기재정정] 전환사채권발행결정"},
                    ],
                }
            ),
        ]
    )

    rows = DartClient("secret", session=fake_session, sleeper=lambda _: None).fetch_disclosures(
        "00123456", date(2026, 1, 1), date(2026, 7, 28)
    )

    assert [call.params["page_no"] for call in fake_session.calls] == ["1", "2"]
    assert all(call.params["last_reprt_at"] == "N" for call in fake_session.calls)
    assert [row["rcept_no"] for row in rows] == ["20260101000001", "20260102000003"]


def test_no_data_status_returns_empty_list() -> None:
    fake_session = FakeSession([FakeResponse({"status": "013", "message": "none"})])
    assert DartClient("secret", session=fake_session).fetch_disclosures(
        "00123456", date(2026, 1, 1), date(2026, 7, 28)
    ) == []


@pytest.mark.parametrize("status", ["020", "800"])
def test_transient_status_retries_exactly_three_times(status: str) -> None:
    fake_session = FakeSession(
        [
            FakeResponse({"status": status}),
            FakeResponse({"status": status}),
            FakeResponse({"status": "000", "total_page": "1", "list": []}),
        ]
    )
    DartClient("secret", session=fake_session, sleeper=lambda _: None).fetch_disclosures(
        "00123456", date(2026, 1, 1), date(2026, 7, 28)
    )
    assert len(fake_session.calls) == 3


def test_unknown_status_and_bad_total_page_raise_sanitized_typed_errors() -> None:
    unknown = FakeSession([FakeResponse({"status": "999", "message": "secret is secret"})])
    with pytest.raises(DartResponseError) as response_error:
        DartClient("secret", session=unknown).fetch_disclosures("00123456", date(2026, 1, 1), date(2026, 1, 2))
    assert "secret" not in str(response_error.value)

    malformed = FakeSession([FakeResponse({"status": "000", "total_page": "wrong", "list": []})])
    with pytest.raises(DartResponseError, match="total_page"):
        DartClient("secret", session=malformed).fetch_disclosures("00123456", date(2026, 1, 1), date(2026, 1, 2))


def test_cb_endpoint_only_accepts_known_submission_and_verifies_returned_receipt() -> None:
    client = DartClient(
        "secret",
        session=FakeSession([FakeResponse({"status": "000", "rcept_no": "wrong", "list": []})]),
    )
    with pytest.raises(ValueError, match="known"):
        client.fetch_cb_records([])
    with pytest.raises(DartResponseError, match="receipt"):
        client.fetch_cb_records(["20260101000001"])


def test_archiving_preserves_exact_bytes_checksum_redacts_key_and_promotes_pair(tmp_path: Path) -> None:
    content = b'{"status":"000", "spaced": true}\n'
    response = RawApiResponse(
        endpoint="https://opendart.fss.or.kr/api/list.json",
        request_params={"corp_code": "00123456", "crtfc_key": "secret", "last_reprt_at": "N"},
        content=content,
        payload={"status": "000", "list": [{"rcept_no": "20260101000001"}]},
        submission_ids=("20260101000001",),
    )
    entry = FixtureCollector().archive_json(response, tmp_path / "raw.json")
    metadata = json.loads((tmp_path / "raw.json.metadata.json").read_text(encoding="utf-8"))

    assert (tmp_path / "raw.json").read_bytes() == content
    assert entry.sha256 == hashlib.sha256(content).hexdigest()
    assert metadata["sha256"] == entry.sha256
    assert metadata["source_url"] == "https://opendart.fss.or.kr/api/list.json"
    assert "secret" not in json.dumps(metadata)
    assert metadata["request_params_redacted"] == {"corp_code": "00123456", "last_reprt_at": "N"}
    assert FixtureCollector.manifest_entries([entry]) == [
        {"path": "raw.json", "sha256": entry.sha256}
    ]


def test_retry_transport_error_does_not_leak_api_key() -> None:
    fake_session = FakeSession(
        [
            FakeResponse({}, error=RuntimeError("https://example/?crtfc_key=secret")),
            FakeResponse({}, error=RuntimeError("https://example/?crtfc_key=secret")),
            FakeResponse({}, error=RuntimeError("https://example/?crtfc_key=secret")),
        ]
    )
    with pytest.raises(DartTemporaryError) as error:
        DartClient("secret", session=fake_session, sleeper=lambda _: None).fetch_disclosures(
            "00123456", date(2026, 1, 1), date(2026, 1, 2)
        )
    assert "secret" not in str(error.value)
