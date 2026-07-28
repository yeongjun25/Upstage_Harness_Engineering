from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

from signaldart.dart_client import RawApiResponse, RawBinaryResponse
from signaldart.handoff_adapter import load_handoff_bundle


ORIGINAL_ID = "20231201000005"
PREVIOUS_ID = "20231201000066"
CORRECTION_ID = "20240124000510"


def _load_script():
    path = Path("scripts/collect_pilot_handoff.py")
    spec = importlib.util.spec_from_file_location("collect_pilot_handoff", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _args(module, output_root: Path):
    return module.build_parser().parse_args(
        [
            "--bundle-id",
            "pilot_date_advanced_20240124000510",
            "--corp-code",
            "00560122",
            "--submission-id",
            PREVIOUS_ID,
            "--submission-id",
            CORRECTION_ID,
            "--output-root",
            str(output_root),
        ]
    )


class FakePilotClient:
    def __init__(self) -> None:
        self.disclosure_queries: list[tuple[str, date, date]] = []
        self.document_ids: list[str] = []
        self.financial_queries: list[tuple[str, int, str, str]] = []
        self.page_bytes: dict[str, bytes] = {}
        self.document_bytes: dict[str, bytes] = {}
        self.financial_bytes: dict[tuple[int, str, str], bytes] = {}

    def fetch_disclosure_pages(self, corp_code: str, start: date, end: date):
        self.disclosure_queries.append((corp_code, start, end))
        receipts = (
            (ORIGINAL_ID, PREVIOUS_ID)
            if start == date(2023, 12, 1)
            else (CORRECTION_ID,)
        )
        unrelated_receipt = f"{receipts[0][:8]}999999"
        payload = {
            "status": "000",
            "total_page": 1,
            "list": [
                *[
                    {
                        "corp_code": corp_code,
                        "corp_name": "한울소재과학",
                        "stock_code": "091440",
                        "report_nm": (
                            "주요사항보고서(전환사채권발행결정)"
                            if receipt == ORIGINAL_ID
                            else "[정정]주요사항보고서(전환사채권발행결정)"
                        ),
                        "rcept_no": receipt,
                        "rcept_dt": receipt[:8],
                        "flr_nm": "한울소재과학",
                    }
                    for receipt in receipts
                ],
                {
                    "corp_code": corp_code,
                    "corp_name": "한울소재과학",
                    "stock_code": "091440",
                    "report_nm": "사업보고서",
                    "rcept_no": unrelated_receipt,
                    "rcept_dt": receipts[0][:8],
                    "flr_nm": "한울소재과학",
                },
            ],
        }
        content = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        for receipt in receipts:
            self.page_bytes[receipt] = content
        return (
            RawApiResponse(
                endpoint="https://opendart.fss.or.kr/api/list.json",
                request_params={
                    "corp_code": corp_code,
                    "bgn_de": receipts[0][:8],
                    "end_de": receipts[0][:8],
                },
                content=content,
                payload=payload,
                submission_ids=(*receipts, unrelated_receipt),
            ),
        )

    def fetch_document(self, submission_id: str):
        self.document_ids.append(submission_id)
        content = b"PK\x03\x04" + submission_id.encode("ascii")
        self.document_bytes[submission_id] = content
        return RawBinaryResponse(
            endpoint="https://opendart.fss.or.kr/api/document.xml",
            request_params={"rcept_no": submission_id},
            content=content,
            submission_ids=(submission_id,),
        )

    def fetch_financial_response(
        self,
        corp_code: str,
        business_year: int,
        report_code: str,
        fs_div: str,
    ):
        self.financial_queries.append(
            (corp_code, business_year, report_code, fs_div)
        )
        financial_submission_id = "20230321000755"
        payload = {
            "status": "000",
            "message": "정상",
            "list": [
                {
                    "rcept_no": financial_submission_id,
                    "reprt_code": report_code,
                    "bsns_year": str(business_year),
                    "corp_code": corp_code,
                    "sj_div": "BS",
                    "account_id": "ifrs-full_Assets",
                    "account_nm": "자산총계",
                    "thstrm_amount": "100000000000",
                    "currency": "KRW",
                }
            ],
        }
        content = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.financial_bytes[(business_year, report_code, fs_div)] = content
        return RawApiResponse(
            endpoint=(
                "https://opendart.fss.or.kr/api/"
                "fnlttSinglAcntAll.json"
            ),
            request_params={
                "corp_code": corp_code,
                "bsns_year": str(business_year),
                "reprt_code": report_code,
                "fs_div": fs_div,
            },
            content=content,
            payload=payload,
            submission_ids=(),
        )


class ShiftedReceiptDateClient(FakePilotClient):
    def fetch_disclosure_pages(self, corp_code: str, start: date, end: date):
        source_date = (
            date(2023, 12, 1)
            if start == date(2023, 12, 2)
            else start
        )
        result = super().fetch_disclosure_pages(
            corp_code,
            source_date,
            source_date,
        )
        self.disclosure_queries[-1] = (corp_code, start, end)
        return result


def test_collects_exact_receipt_day_pages_and_documents_as_valid_handoff(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    client = FakePilotClient()

    assert module.main(_args(module, tmp_path), client_factory=lambda _: client) == 0

    bundle_root = tmp_path / "pilot_date_advanced_20240124000510"
    bundle = load_handoff_bundle(bundle_root)
    assert client.disclosure_queries == [
        ("00560122", date(2023, 12, 1), date(2023, 12, 1)),
        ("00560122", date(2024, 1, 24), date(2024, 1, 24)),
    ]
    assert client.document_ids == [PREVIOUS_ID, CORRECTION_ID]
    assert bundle.file(
        f"disclosures/{PREVIOUS_ID}.json"
    ).data == client.page_bytes[PREVIOUS_ID]
    assert bundle.file(
        f"disclosures/{CORRECTION_ID}.json"
    ).data == client.page_bytes[CORRECTION_ID]
    assert bundle.file(
        f"documents/{PREVIOUS_ID}.zip"
    ).data == client.document_bytes[PREVIOUS_ID]
    assert bundle.file(
        f"documents/{CORRECTION_ID}.zip"
    ).data == client.document_bytes[CORRECTION_ID]
    assert {
        (item.spec.role, item.spec.submission_ids)
        for item in bundle.files
    } == {
        (
            "disclosure_page",
            (
                ORIGINAL_ID,
                PREVIOUS_ID,
                f"{PREVIOUS_ID[:8]}999999",
            ),
        ),
        (
            "disclosure_page",
            (CORRECTION_ID, f"{CORRECTION_ID[:8]}999999"),
        ),
        ("document", (PREVIOUS_ID,)),
        ("document", (CORRECTION_ID,)),
    }
    assert "secret" not in (
        bundle_root / "handoff-manifest.yaml"
    ).read_text(encoding="utf-8")


def test_short_staging_name_keeps_long_valid_bundle_under_windows_path_limit(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    output_root = tmp_path / ("x" * 60)
    client = FakePilotClient()

    assert module.main(
        _args(module, output_root),
        client_factory=lambda _: client,
    ) == 0

    load_handoff_bundle(
        output_root / "pilot_date_advanced_20240124000510"
    )


def test_accepts_original_previous_and_target_receipts_in_chronological_order(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    args = _args(module, tmp_path)
    args.submission_ids = [ORIGINAL_ID, PREVIOUS_ID, CORRECTION_ID]
    client = FakePilotClient()

    assert module.main(args, client_factory=lambda _: client) == 0

    bundle = load_handoff_bundle(
        tmp_path / "pilot_date_advanced_20240124000510"
    )
    assert client.document_ids == [
        ORIGINAL_ID,
        PREVIOUS_ID,
        CORRECTION_ID,
    ]
    assert {
        item.spec.submission_ids
        for item in bundle.files
        if item.spec.role == "document"
    } == {
        (ORIGINAL_ID,),
        (PREVIOUS_ID,),
        (CORRECTION_ID,),
    }


def test_receipt_date_override_handles_submission_published_next_day(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    args = _args(module, tmp_path)
    args.submission_ids = [ORIGINAL_ID, CORRECTION_ID]
    args.receipt_dates = [f"{ORIGINAL_ID}=2023-12-02"]
    client = ShiftedReceiptDateClient()

    assert module.main(args, client_factory=lambda _: client) == 0

    assert client.disclosure_queries[0] == (
        "00560122",
        date(2023, 12, 2),
        date(2023, 12, 2),
    )


def test_collects_explicit_financial_query_with_as_of_context(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_script()
    monkeypatch.setenv("OPENDART_API_KEY", "secret")
    args = _args(module, tmp_path)
    args.financial_queries = ["2022:11011:CFS"]
    client = FakePilotClient()

    assert module.main(args, client_factory=lambda _: client) == 0

    bundle = load_handoff_bundle(
        tmp_path / "pilot_date_advanced_20240124000510"
    )
    financial = bundle.file("financials/20230321000755-CFS.json")
    assert client.financial_queries == [
        ("00560122", 2022, "11011", "CFS")
    ]
    assert financial.data == client.financial_bytes[(2022, "11011", "CFS")]
    assert financial.spec.role == "financial_rows"
    assert financial.spec.financial_submission_id == "20230321000755"
    assert financial.spec.receipt_date == date(2023, 3, 21)
    assert financial.spec.business_year == 2022
    assert financial.spec.report_code == "11011"
    assert financial.spec.fs_div == "CFS"
