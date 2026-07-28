from __future__ import annotations

import hashlib
import json
import traceback
from datetime import date
from pathlib import Path

import pytest

from signaldart.dart_client import (
    DartClient,
    DartResponseError,
    DartTemporaryError,
    FixtureCollector,
    RawApiResponse,
    RawBinaryResponse,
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


def test_cb_raw_response_preserves_013_bytes() -> None:
    raw = b'{"status":"013","message":"none"}'
    client = DartClient(
        "secret",
        session=FakeSession(
            [FakeResponse({"status": "013", "message": "none"}, content=raw)]
        ),
    )

    response = client.fetch_cb_response(
        "00126380", date(2020, 1, 1), date(2026, 7, 28)
    )

    assert response.content == raw
    assert response.payload["status"] == "013"
    assert response.submission_ids == ()


def test_financial_raw_response_preserves_request_context_and_013() -> None:
    raw = b'{"status":"013","message":"none"}'
    client = DartClient(
        "secret",
        session=FakeSession(
            [FakeResponse({"status": "013", "message": "none"}, content=raw)]
        ),
    )

    response = client.fetch_financial_response(
        "00605522", 2024, "11011", "CFS"
    )

    assert response.content == raw
    assert response.request_params == {
        "corp_code": "00605522",
        "bsns_year": "2024",
        "reprt_code": "11011",
        "fs_div": "CFS",
    }


def test_document_014_is_an_explicit_absence_without_retry() -> None:
    session = FakeSession(
        [
            FakeResponse(
                {},
                content=(
                    b"<result><status>014</status>"
                    b"<message>none</message></result>"
                ),
            )
        ]
    )

    assert (
        DartClient("secret", session=session).fetch_document("20260710000001")
        is None
    )
    assert len(session.calls) == 1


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


def test_cb_endpoint_uses_corp_and_first_receipt_range_and_preserves_raw_response() -> None:
    content = b'{"status":"000","list":[{"rcept_no":"20260101000001"}]}\n'
    session = FakeSession(
        [
            FakeResponse(
                {
                    "status": "000",
                    "list": [{"rcept_no": "20260101000001"}],
                },
                content=content,
            )
        ]
    )
    response = DartClient("secret", session=session).fetch_cb_records(
        "00123456",
        date(2025, 1, 1),
        date(2026, 1, 2),
        ["20260101000001"],
    )

    assert session.calls[0].params == {
        "crtfc_key": "secret",
        "corp_code": "00123456",
        "bgn_de": "20250101",
        "end_de": "20260102",
    }
    assert response.content == content
    assert response.submission_ids == ("20260101000001",)
    assert response.payload["list"] == [{"rcept_no": "20260101000001"}]


def test_cb_endpoint_requires_a_nonempty_unique_known_set_without_requesting() -> None:
    session = FakeSession([])
    client = DartClient("secret", session=session)
    with pytest.raises(ValueError, match="known"):
        client.fetch_cb_records(
            "00123456", date(2025, 1, 1), date(2026, 1, 2), []
        )
    with pytest.raises(ValueError, match="duplicate"):
        client.fetch_cb_records(
            "00123456",
            date(2025, 1, 1),
            date(2026, 1, 2),
            ["20260101000001", "20260101000001"],
        )
    assert session.calls == []


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([{"rcept_no": "20260101000099"}], "unknown"),
        ([{"rcept_no": "20260101000001"}, {"rcept_no": "20260101000001"}], "duplicate"),
        ([{"rcept_no": "20260101000001"}], "missing"),
    ],
)
def test_cb_endpoint_rejects_unknown_duplicate_and_missing_rows(
    rows: list[dict[str, str]], match: str
) -> None:
    client = DartClient(
        "secret",
        session=FakeSession([FakeResponse({"status": "000", "list": rows})]),
    )
    with pytest.raises(DartResponseError, match=match):
        client.fetch_cb_records(
            "00123456",
            date(2025, 1, 1),
            date(2026, 1, 2),
            ["20260101000001", "20260102000002"],
        )


def test_cb_endpoint_no_data_is_failure_for_nonempty_known_set() -> None:
    client = DartClient(
        "secret",
        session=FakeSession([FakeResponse({"status": "013", "message": "none"})]),
    )
    with pytest.raises(DartResponseError, match="missing"):
        client.fetch_cb_records(
            "00123456",
            date(2025, 1, 1),
            date(2026, 1, 2),
            ["20260101000001"],
        )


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
        {"path": "raw.json", "sha256": entry.sha256},
        {"path": "raw.json.metadata.json", "sha256": entry.metadata_sha256},
    ]


def test_archive_second_promotion_failure_removes_new_pair(tmp_path: Path) -> None:
    destination = tmp_path / "raw.bin"

    def fail_second(source: Path, target: Path) -> None:
        if target.name.endswith(".metadata.json"):
            raise OSError("simulated metadata promotion failure")
        source.replace(target)

    response = RawBinaryResponse(
        endpoint="https://opendart.fss.or.kr/api/document.xml",
        request_params={"rcept_no": "20260101000001"},
        content=b"document bytes",
        submission_ids=("20260101000001",),
    )
    with pytest.raises(OSError, match="metadata promotion"):
        FixtureCollector(replacer=fail_second).archive_bytes(response, destination)

    assert not destination.exists()
    assert not (tmp_path / "raw.bin.metadata.json").exists()


def test_archive_never_overwrites_existing_pair(tmp_path: Path) -> None:
    destination = tmp_path / "raw.bin"
    metadata_path = tmp_path / "raw.bin.metadata.json"
    destination.write_bytes(b"previous payload")
    metadata_path.write_bytes(b"previous metadata")
    response = RawBinaryResponse(
        endpoint="https://opendart.fss.or.kr/api/document.xml",
        request_params={},
        content=b"new payload",
        submission_ids=("20260101000001",),
    )

    with pytest.raises(FileExistsError):
        FixtureCollector().archive_bytes(response, destination)

    assert destination.read_bytes() == b"previous payload"
    assert metadata_path.read_bytes() == b"previous metadata"


def test_archive_root_rejects_destination_outside_before_writing(tmp_path: Path) -> None:
    root = tmp_path / "case"
    root.mkdir()
    outside = tmp_path / "outside.bin"
    response = RawBinaryResponse(
        endpoint="https://opendart.fss.or.kr/api/document.xml",
        request_params={},
        content=b"payload",
        submission_ids=("20260101000001",),
    )

    with pytest.raises(ValueError, match="escapes archive root"):
        FixtureCollector(archive_root=root).archive_bytes(response, outside)

    assert not outside.exists()
    assert not (tmp_path / "outside.bin.metadata.json").exists()


def test_retry_transport_error_does_not_leak_api_key() -> None:
    api_key = "TOP-SECRET-KEY-9274"
    fake_session = FakeSession(
        [
            FakeResponse({}, error=RuntimeError(f"https://example/?crtfc_key={api_key}")),
            FakeResponse({}, error=RuntimeError(f"https://example/?crtfc_key={api_key}")),
            FakeResponse({}, error=RuntimeError(f"https://example/?crtfc_key={api_key}")),
        ]
    )
    with pytest.raises(DartTemporaryError) as error:
        DartClient(api_key, session=fake_session, sleeper=lambda _: None).fetch_disclosures(
            "00123456", date(2026, 1, 1), date(2026, 1, 2)
        )
    formatted = "".join(traceback.format_exception(error.value))
    assert error.value.__cause__ is None
    assert api_key not in formatted


def test_document_transport_error_traceback_does_not_leak_api_key() -> None:
    api_key = "TOP-SECRET-KEY-9274"
    fake_session = FakeSession(
        [FakeResponse({}, error=RuntimeError(f"crtfc_key={api_key}")) for _ in range(3)]
    )
    with pytest.raises(DartTemporaryError) as error:
        DartClient(api_key, session=fake_session, sleeper=lambda _: None).fetch_document(
            "20260101000001"
        )
    assert error.value.__cause__ is None
    assert api_key not in "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "TOP-SECRET-KEY-9274"},
        {"status": "000", "total_page": "TOP-SECRET-KEY-9274", "list": []},
    ],
)
def test_malformed_response_traceback_does_not_echo_secret_payload(
    payload: dict[str, object],
) -> None:
    api_key = "TOP-SECRET-KEY-9274"
    with pytest.raises(DartResponseError) as error:
        DartClient(
            api_key,
            session=FakeSession([FakeResponse(payload)]),
            sleeper=lambda _: None,
        ).fetch_disclosures("00123456", date(2026, 1, 1), date(2026, 1, 2))
    assert error.value.__cause__ is None
    assert api_key not in "".join(traceback.format_exception(error.value))
