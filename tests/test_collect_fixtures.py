from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from signaldart.dart_client import (
    DartClient,
    DartResponseError,
    RawApiResponse,
    RawBinaryResponse,
)


def _load_script():
    path = Path("scripts/collect_fixtures.py")
    spec = importlib.util.spec_from_file_location("collect_fixtures", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _args(module, output_root: Path, case_id: str = "cb-case-1"):
    return module.build_parser().parse_args(
        [
            "--case-id",
            case_id,
            "--corp-code",
            "00123456",
            "--start",
            "2026-01-01",
            "--end",
            "2026-01-02",
            "--first-receipt-start",
            "2025-01-01",
            "--first-receipt-end",
            "2026-01-02",
            "--output-root",
            str(output_root),
        ]
    )


class FakeCollectorClient:
    def __init__(
        self,
        *,
        fail_document: bool = False,
        empty: bool = False,
        response_bytes: bytes | None = None,
        structured_rows: list[dict[str, str]] | None = None,
        structured_status: str = "000",
    ) -> None:
        self.fail_document = fail_document
        self.empty = empty
        self.response_bytes = (
            response_bytes
            if response_bytes is not None
            else b'{"status":"000","total_page":1,"list":[]}'
        )
        self.structured_rows = (
            [{"rcept_no": "20260101000001"}]
            if structured_rows is None
            else structured_rows
        )
        self.structured_status = structured_status
        self.cb_query: tuple[object, ...] | None = None
        self.cb_ids: tuple[str, ...] = ()
        self.document_ids: list[str] = []

    def fetch_disclosure_pages(self, corp_code, start, end):
        if self.empty:
            return ()
        return (
            RawApiResponse(
                endpoint="https://opendart.fss.or.kr/api/list.json",
                request_params={"corp_code": corp_code, "crtfc_key": "secret"},
                content=self.response_bytes,
                payload={
                    "status": "000",
                    "total_page": 1,
                    "list": [
                        {"rcept_no": "20260101000001", "report_nm": "전환사채권발행결정"},
                        {"rcept_no": "20260101000002", "report_nm": "사업보고서"},
                    ],
                },
                submission_ids=("20260101000001", "20260101000002"),
            ),
        )

    def fetch_cb_records(
        self, corp_code, first_receipt_start, first_receipt_end, submission_ids
    ):
        self.cb_query = (corp_code, first_receipt_start, first_receipt_end)
        self.cb_ids = tuple(submission_ids)
        payload = {"status": self.structured_status, "list": self.structured_rows}
        return RawApiResponse(
            endpoint="https://opendart.fss.or.kr/api/cvbdIsDecsn.json",
            request_params={
                "corp_code": corp_code,
                "bgn_de": first_receipt_start.strftime("%Y%m%d"),
                "end_de": first_receipt_end.strftime("%Y%m%d"),
                "crtfc_key": "secret",
            },
            content=json.dumps(payload, separators=(",", ":")).encode(),
            payload=payload,
            submission_ids=tuple(
                row["rcept_no"]
                for row in self.structured_rows
                if "rcept_no" in row
            ),
        )

    def fetch_document(self, submission_id):
        self.document_ids.append(submission_id)
        if self.fail_document:
            raise RuntimeError("simulated document failure")
        return RawBinaryResponse(
            endpoint="https://opendart.fss.or.kr/api/document.xml",
            request_params={"rcept_no": submission_id, "crtfc_key": "secret"},
            content=b"PK exact document bytes",
            submission_ids=(submission_id,),
        )


def test_cli_requires_api_key_before_constructing_client(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    args = _args(module, tmp_path)
    monkeypatch.delenv("OPENDART_API_KEY", raising=False)
    called = False

    def factory(_):
        nonlocal called
        called = True
        raise AssertionError("must not construct a session")

    assert args.corp_code == "00123456"
    assert args.api_key_env == "OPENDART_API_KEY"
    assert module.main(args, client_factory=factory) == 2
    assert called is False
    assert not (tmp_path / "cb-case-1").exists()


@pytest.mark.parametrize("case_id", ["../escape", "a/b", ".", "a\\b", "space here"])
def test_cli_rejects_path_unsafe_case_ids(case_id: str, tmp_path: Path) -> None:
    module = _load_script()
    with pytest.raises(SystemExit):
        _args(module, tmp_path, case_id)


def test_explicit_collection_archives_list_cb_and_documents_then_publishes_once(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    client = FakeCollectorClient()

    assert module.main(_args(module, tmp_path), client_factory=lambda _: client) == 0

    final = tmp_path / "cb-case-1"
    assert client.cb_ids == ("20260101000001",)
    assert client.cb_query == (
        "00123456",
        date(2025, 1, 1),
        date(2026, 1, 2),
    )
    assert client.document_ids == ["20260101000001"]
    assert (final / "disclosures" / "list_page_001.json").exists()
    structured = final / "cb" / "cvbdIsDecsn.json"
    assert structured.exists()
    assert json.loads(structured.read_text(encoding="utf-8"))["list"] == [
        {"rcept_no": "20260101000001"}
    ]
    structured_metadata = json.loads(
        (final / "cb" / "cvbdIsDecsn.json.metadata.json").read_text(encoding="utf-8")
    )
    assert structured_metadata["submission_ids"] == ["20260101000001"]
    assert (final / "documents" / "20260101000001.zip").read_bytes() == b"PK exact document bytes"
    manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
    manifest_paths = [item["path"] for item in manifest["entries"]]
    assert manifest_paths == sorted(manifest_paths)
    assert len(manifest_paths) == 6
    assert "secret" not in "".join(path.read_text(encoding="utf-8", errors="ignore") for path in final.rglob("*") if path.is_file())
    assert not list(tmp_path.glob(".cb-case-1.staging-*"))


@pytest.mark.parametrize(
    ("structured_rows", "structured_status", "match"),
    [
        ([], "000", "missing"),
        ([{"rcept_no": "20260101000001"}, {"rcept_no": "20260101000001"}], "000", "duplicate"),
        ([{"rcept_no": "20260101000099"}], "000", "unknown"),
        ([], "013", "missing"),
    ],
)
def test_incomplete_structured_collection_is_not_published(
    monkeypatch,
    tmp_path: Path,
    structured_rows: list[dict[str, str]],
    structured_status: str,
    match: str,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    with pytest.raises(DartResponseError, match=match):
        module.main(
            _args(module, tmp_path),
            client_factory=lambda _: FakeCollectorClient(
                structured_rows=structured_rows,
                structured_status=structured_status,
            ),
        )
    assert not (tmp_path / "cb-case-1").exists()
    assert not list(tmp_path.glob(".cb-case-1.staging-*"))


def test_collection_failure_leaves_no_case_or_staging_directory(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    with pytest.raises(RuntimeError, match="document failure"):
        module.main(
            _args(module, tmp_path),
            client_factory=lambda _: FakeCollectorClient(fail_document=True),
        )
    assert not (tmp_path / "cb-case-1").exists()
    assert not list(tmp_path.glob(".cb-case-1.staging-*"))


def test_server_response_that_echoes_secret_is_not_published(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    api_key = "TOP-SECRET-KEY-9274"
    monkeypatch.setenv("OPENDART_API_KEY", api_key)
    with pytest.raises(ValueError, match="secret"):
        module.main(
            _args(module, tmp_path),
            client_factory=lambda _: FakeCollectorClient(
                response_bytes=f'{{"echo":"{api_key}"}}'.encode()
            ),
        )
    assert not (tmp_path / "cb-case-1").exists()
    assert not list(tmp_path.glob(".cb-case-1.staging-*"))


def test_empty_collection_publishes_valid_empty_case_without_partial_files(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    assert module.main(
        _args(module, tmp_path), client_factory=lambda _: FakeCollectorClient(empty=True)
    ) == 0
    manifest = json.loads((tmp_path / "cb-case-1" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["submission_ids"] == []
    assert manifest["entries"] == []


def test_existing_case_is_never_overwritten(monkeypatch, tmp_path: Path) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    final = tmp_path / "cb-case-1"
    final.mkdir()
    (final / "marker").write_text("original", encoding="utf-8")
    with pytest.raises(FileExistsError):
        module.main(_args(module, tmp_path), client_factory=lambda _: FakeCollectorClient())
    assert (final / "marker").read_text(encoding="utf-8") == "original"


def test_production_factory_constructs_injected_requests_session_only_when_called() -> None:
    module = _load_script()
    session = object()
    client = module.build_live_client("secret", session_factory=lambda: session)
    assert isinstance(client, DartClient)
    assert client.session is session


def test_manifest_validation_rejects_payload_without_metadata(tmp_path: Path) -> None:
    module = _load_script()
    payload = tmp_path / "raw.json"
    payload.write_bytes(b"raw")
    manifest = {
        "entries": [
            {
                "path": "raw.json",
                "sha256": __import__("hashlib").sha256(b"raw").hexdigest(),
            }
        ]
    }
    with pytest.raises(ValueError, match="sidecar"):
        module._write_and_validate_manifest(
            tmp_path, manifest, forbidden_value="TOP-SECRET-KEY-9274"
        )
