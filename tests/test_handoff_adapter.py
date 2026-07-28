from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path

import pytest
import yaml

from signaldart.handoff_adapter import (
    HandoffIntegrityError,
    HandoffValidationError,
    build_replay_case,
    load_handoff_bundle,
    load_stage_plan,
)
from signaldart.config import load_watchlist
from signaldart.replay_loader import load_replay_case
from signaldart.runner import RunnerExecutionError, _financial_rows
from signaldart.schemas import FinancialReportCandidate


CORP_CODES = (
    "00126380",
    "00164779",
    "00199252",
    "00453929",
    "00101044",
    "00111111",
    "00961774",
    "00605522",
)
LIST_ENDPOINT = "https://opendart.fss.or.kr/api/list.json"
FINANCIAL_ENDPOINT = (
    "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
)
CB_ENDPOINT = "https://opendart.fss.or.kr/api/cvbdIsDecsn.json"
DOCUMENT_ENDPOINT = "https://opendart.fss.or.kr/api/document.xml"
ROOT = Path(__file__).parents[1]


def _json_bytes(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _source_entry(
    relative_path: str,
    data: bytes,
    corp_code: str,
    *,
    role: str = "disclosure_page",
    **extra: object,
) -> dict[str, object]:
    return {
        "path": relative_path,
        "role": role,
        "corp_code": corp_code,
        "sha256": hashlib.sha256(data).hexdigest(),
        "endpoint": {
            "disclosure_page": LIST_ENDPOINT,
            "cb_response": CB_ENDPOINT,
            "financial_rows": FINANCIAL_ENDPOINT,
            "document": DOCUMENT_ENDPOINT,
        }[role],
        "collected_at": "2026-07-28T12:00:00+09:00",
        "submission_ids": [],
        **extra,
    }


def _write_handoff(
    root: Path,
    *,
    entries: list[tuple[dict[str, object], bytes]] | None = None,
    manifest_mutation: object | None = None,
) -> tuple[dict[str, object], dict[str, bytes]]:
    if entries is None:
        entries = []
        for corp_code in CORP_CODES:
            data = _json_bytes({"status": "013", "message": "조회된 데이타가 없습니다."})
            relative_path = f"disclosures/{corp_code}-page-001.json"
            entries.append((_source_entry(relative_path, data, corp_code), data))

    files: dict[str, bytes] = {}
    manifest: dict[str, object] = {
        "schema_version": "1.0",
        "bundle_id": "team-source",
        "source": "OpenDART",
        "timezone": "Asia/Seoul",
        "query": {
            "start_date": "2023-01-01",
            "end_date": "2026-07-28",
        },
        "files": [entry for entry, _ in entries],
    }
    if manifest_mutation is not None:
        manifest_mutation(manifest)
    root.mkdir(parents=True)
    for entry, data in entries:
        relative_path = str(entry["path"])
        destination = root / Path(*relative_path.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        files[relative_path] = data
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return manifest, files


def _complete_source_entries() -> list[tuple[dict[str, object], bytes]]:
    entries: list[tuple[dict[str, object], bytes]] = []
    original = "20260701000001"
    correction = "20260710000002"
    for corp_code in CORP_CODES:
        if corp_code == "00126380":
            payload = {
                "status": "000",
                "message": "정상",
                "page_no": 1,
                "page_count": 100,
                "total_count": 2,
                "total_page": 1,
                "list": [
                    {
                        "rcept_no": original,
                        "corp_code": corp_code,
                        "corp_name": "삼성전자",
                        "rcept_dt": "20260701",
                        "report_nm": "주요사항보고서(전환사채권발행결정)",
                    },
                    {
                        "rcept_no": correction,
                        "corp_code": corp_code,
                        "corp_name": "삼성전자",
                        "rcept_dt": "20260710",
                        "report_nm": (
                            "[기재정정]주요사항보고서"
                            "(전환사채권발행결정)"
                        ),
                    },
                ],
            }
            submission_ids = [original, correction]
        else:
            payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
            submission_ids = []
        data = _json_bytes(payload)
        path = f"disclosures/{corp_code}-page-001.json"
        entry = _source_entry(path, data, corp_code)
        entry["submission_ids"] = submission_ids
        entries.append((entry, data))

    cb_data = _json_bytes(
        {
            "status": "000",
            "message": "정상",
            "list": [
                {
                    "rcept_no": original,
                    "corp_code": "00126380",
                    "bd_tm": "3회",
                    "bd_knd": "무기명식 무보증 사모 전환사채",
                    "bddd": "20260701",
                    "bd_fta": "10000000000",
                    "pymd": "20260801",
                },
                {
                    "rcept_no": correction,
                    "corp_code": "00126380",
                    "bd_tm": "3회",
                    "bd_knd": "무기명식 무보증 사모 전환사채",
                    "bddd": "20260701",
                    "bd_fta": "10000000000",
                    "pymd": "20260915",
                },
            ],
        }
    )
    cb_entry = _source_entry(
        "cb/00126380-cvbdIsDecsn.json",
        cb_data,
        "00126380",
        role="cb_response",
    )
    cb_entry["submission_ids"] = [original, correction]
    entries.append((cb_entry, cb_data))

    financial_id = "20260331000003"
    financial_data = _json_bytes(
        {
            "status": "000",
            "message": "정상",
            "list": [
                {
                    "sj_div": "BS",
                    "account_id": "ifrs-full_Assets",
                    "account_nm": "자산총계",
                    "currency": "KRW",
                    "thstrm_amount": "100000000000",
                },
                {
                    "sj_div": "BS",
                    "account_id": "ifrs-full_Liabilities",
                    "account_nm": "부채총계",
                    "currency": "KRW",
                    "thstrm_amount": "30000000000",
                    "frmtrm_amount": "25000000000",
                },
                {
                    "sj_div": "BS",
                    "account_id": "ifrs-full_Equity",
                    "account_nm": "자본총계",
                    "currency": "KRW",
                    "thstrm_amount": "70000000000",
                    "frmtrm_amount": "65000000000",
                },
                {
                    "sj_div": "CF",
                    "account_id": (
                        "ifrs-full_"
                        "CashFlowsFromUsedInOperatingActivities"
                    ),
                    "account_nm": "영업활동현금흐름",
                    "currency": "KRW",
                    "thstrm_amount": "-1000000000",
                    "frmtrm_amount": "-500000000",
                },
            ],
        }
    )
    financial_entry = _source_entry(
        f"financials/{financial_id}-CFS.json",
        financial_data,
        "00126380",
        role="financial_rows",
        financial_submission_id=financial_id,
        receipt_date="2026-03-31",
        business_year=2025,
        report_code="11011",
        fs_div="CFS",
    )
    financial_entry["submission_ids"] = [financial_id]
    entries.append((financial_entry, financial_data))

    for submission_id in (original, correction):
        document_data = b"PK\x03\x04" + submission_id.encode("ascii")
        document_entry = _source_entry(
            f"documents/{submission_id}.zip",
            document_data,
            "00126380",
            role="document",
        )
        document_entry["submission_ids"] = [submission_id]
        entries.append((document_entry, document_data))
    return entries


def _write_stage_plan(path: Path) -> None:
    path.write_text(
        """
case_id: watchlist-8-cb
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: []
stages:
  - name: T1
    as_of_datetime: "2026-07-01T18:00:00+09:00"
    visible_submission_ids: ["20260701000001"]
  - name: T2
    as_of_datetime: "2026-07-10T18:00:00+09:00"
    visible_submission_ids:
      - "20260701000001"
      - "20260710000002"
""".strip(),
        encoding="utf-8",
    )


def _write_history_stage_plan(path: Path) -> None:
    path.write_text(
        """
case_id: watchlist-8-history
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids:
  - "20260701000001"
  - "20260710000002"
stages:
  - name: T1
    as_of_datetime: "2026-07-11T18:00:00+09:00"
    visible_submission_ids: []
""".strip(),
        encoding="utf-8",
    )


def test_loads_checksum_bound_eight_company_bundle(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    _, source_files = _write_handoff(root)

    bundle = load_handoff_bundle(root)

    assert bundle.manifest.bundle_id == "team-source"
    assert len(bundle.files) == 8
    expected_path = "disclosures/00126380-page-001.json"
    assert bundle.file(expected_path).data == source_files[expected_path]


def test_rejects_checksum_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    manifest, _ = _write_handoff(root)
    manifest["files"][0]["sha256"] = "0" * 64
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(HandoffIntegrityError, match="checksum"):
        load_handoff_bundle(root)


def test_rejects_path_escape_before_reading(tmp_path: Path) -> None:
    root = tmp_path / "handoff"

    def escape(manifest: dict[str, object]) -> None:
        manifest["files"][0]["path"] = "../outside.json"

    _write_handoff(root, manifest_mutation=escape)

    with pytest.raises(HandoffIntegrityError, match="safe relative path"):
        load_handoff_bundle(root)


def test_rejects_unlisted_regular_file(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    _write_handoff(root)
    (root / "unlisted.json").write_bytes(b"{}")

    with pytest.raises(HandoffIntegrityError, match="unlisted"):
        load_handoff_bundle(root)


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_rejects_linked_source_file(tmp_path: Path, link_kind: str) -> None:
    root = tmp_path / "handoff"
    manifest, _ = _write_handoff(root)
    first = manifest["files"][0]
    original = root / Path(*str(first["path"]).split("/"))
    linked = original.with_name("linked.json")
    if link_kind == "symlink":
        try:
            linked.symlink_to(original)
        except OSError:
            pytest.skip("symlinks are unavailable")
    else:
        os.link(original, linked)
    manifest["files"].append(
        _source_entry(
            linked.relative_to(root).as_posix(),
            linked.read_bytes(),
            str(first["corp_code"]),
        )
    )
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(HandoffIntegrityError, match="link"):
        load_handoff_bundle(root)


def test_rejects_credential_key_in_text_payload(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    secret_shaped = _json_bytes(
        {"status": "000", "crtfc_key": "must-not-be-retained", "list": []}
    )
    entries = [
        (
            _source_entry(
                "disclosures/00126380-page-001.json",
                secret_shaped,
                "00126380",
            ),
            secret_shaped,
        )
    ]
    _write_handoff(root, entries=entries)

    with pytest.raises(HandoffIntegrityError, match="credential"):
        load_handoff_bundle(root)


def test_financial_role_requires_complete_request_context(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    data = _json_bytes({"status": "000", "list": []})
    entries = [
        (
            _source_entry(
                "financials/20260331000001-CFS.json",
                data,
                "00126380",
                role="financial_rows",
            ),
            data,
        )
    ]
    _write_handoff(root, entries=entries)

    with pytest.raises(HandoffValidationError, match="financial request context"):
        load_handoff_bundle(root)


def test_nonfinancial_role_forbids_financial_request_context(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    data = _json_bytes({"status": "013"})
    entry = _source_entry(
        "disclosures/00126380-page-001.json",
        data,
        "00126380",
        fs_div="CFS",
    )
    _write_handoff(root, entries=[(entry, data)])

    with pytest.raises(HandoffValidationError, match="financial request context"):
        load_handoff_bundle(root)


def test_load_stage_plan_rejects_history_visibility_overlap(
    tmp_path: Path,
) -> None:
    plan_path = tmp_path / "stage-plan.yaml"
    plan_path.write_text(
        """
case_id: watchlist-8-cb
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: ["20260701000001"]
stages:
  - name: T1
    as_of_datetime: "2026-07-01T18:00:00+09:00"
    visible_submission_ids: ["20260701000001"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(HandoffValidationError, match="history.*visible"):
        load_stage_plan(plan_path)


def test_builds_loader_valid_t1_t2_case(tmp_path: Path) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=_complete_source_entries())
    plan_path = tmp_path / "stage-plan.yaml"
    _write_stage_plan(plan_path)
    output_root = tmp_path / "replay" / "cases"

    case_path = build_replay_case(
        load_handoff_bundle(source_root),
        load_stage_plan(plan_path),
        load_watchlist(ROOT / "config" / "watchlist.csv"),
        output_root,
    )
    t1 = load_replay_case(output_root, "watchlist-8-cb", "T1")
    t2 = load_replay_case(output_root, "watchlist-8-cb", "T2")

    assert case_path == output_root.resolve() / "watchlist-8-cb"
    assert [item.submission_id for item in t1.disclosures] == [
        "20260701000001"
    ]
    assert [item.submission_id for item in t2.disclosures] == [
        "20260701000001",
        "20260710000002",
    ]


def test_history_seed_builds_one_canonical_corrected_event(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=_complete_source_entries())
    plan_path = tmp_path / "history-stage-plan.yaml"
    _write_history_stage_plan(plan_path)
    output_root = tmp_path / "replay" / "cases"

    build_replay_case(
        load_handoff_bundle(source_root),
        load_stage_plan(plan_path),
        load_watchlist(ROOT / "config" / "watchlist.csv"),
        output_root,
    )
    bundle = load_replay_case(output_root, "watchlist-8-history", "T1")

    assert len(bundle.history_events) == 1
    event = bundle.history_events[0]
    assert event.original_submission_id == "20260701000001"
    assert event.latest_submission_id == "20260710000002"
    assert event.correction_count == 1


def test_build_preserves_source_and_refuses_destination_overwrite(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=_complete_source_entries())
    source_before = _tree_hash(source_root)
    plan_path = tmp_path / "stage-plan.yaml"
    _write_stage_plan(plan_path)
    bundle = load_handoff_bundle(source_root)
    plan = load_stage_plan(plan_path)
    watchlist = load_watchlist(ROOT / "config" / "watchlist.csv")
    output_root = tmp_path / "replay" / "cases"

    first = build_replay_case(bundle, plan, watchlist, output_root)
    first_hash = _tree_hash(first)
    with pytest.raises(FileExistsError, match="already exists"):
        build_replay_case(bundle, plan, watchlist, output_root)

    assert _tree_hash(source_root) == source_before
    assert _tree_hash(first) == first_hash


def test_failed_submission_closure_leaves_no_partial_case(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=_complete_source_entries())
    plan_path = tmp_path / "invalid-stage-plan.yaml"
    plan_path.write_text(
        """
case_id: broken-case
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: []
stages:
  - name: T1
    as_of_datetime: "2026-07-11T18:00:00+09:00"
    visible_submission_ids: ["20260711000099"]
""".strip(),
        encoding="utf-8",
    )
    output_root = tmp_path / "replay" / "cases"

    with pytest.raises(HandoffValidationError, match="missing disclosures"):
        build_replay_case(
            load_handoff_bundle(source_root),
            load_stage_plan(plan_path),
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            output_root,
        )

    assert not (output_root / "broken-case").exists()
    assert not list(output_root.glob(".broken-case.staging-*"))


def _financial_envelope(
    *,
    corp_code: str = "00126380",
    fs_div: str = "CFS",
    raw_sha256: str = "a" * 64,
) -> bytes:
    return _json_bytes(
        {
            "request_context": {
                "corp_code": corp_code,
                "business_year": 2025,
                "report_code": "11011",
                "fs_div": fs_div,
                "raw_sha256": raw_sha256,
            },
            "list": [
                {
                    "account_id": "ifrs-full_Assets",
                    "account_nm": "자산총계",
                    "currency": "KRW",
                    "thstrm_amount": "100",
                }
            ],
        }
    )


def _financial_candidate(
    *,
    fs_div: str = "CFS",
) -> FinancialReportCandidate:
    return FinancialReportCandidate(
        corp_code="00126380",
        receipt_date=date(2026, 3, 31),
        financial_submission_id="20260331000003",
        business_year=2025,
        report_code="11011",
        fs_div=fs_div,
        raw_rows_path="financial_rows/20260331000003-CFS.json",
    )


def test_financial_request_context_binds_missing_row_division() -> None:
    payload = _financial_envelope()
    decoded_before = json.loads(payload)["list"]

    rows = _financial_rows(payload, _financial_candidate())

    assert rows[0]["fs_div"] == "CFS"
    assert json.loads(payload)["list"] == decoded_before
    assert "fs_div" not in decoded_before[0]


@pytest.mark.parametrize(
    ("payload", "candidate", "message"),
    [
        (_json_bytes({"list": []}), _financial_candidate(), "request_context"),
        (
            _financial_envelope(fs_div="CFS"),
            _financial_candidate(fs_div="OFS"),
            "candidate",
        ),
        (
            _financial_envelope(corp_code="00164779"),
            _financial_candidate(),
            "candidate",
        ),
        (
            _financial_envelope(raw_sha256="BAD"),
            _financial_candidate(),
            "raw_sha256",
        ),
    ],
)
def test_financial_request_context_rejects_unproven_provenance(
    payload: bytes,
    candidate: FinancialReportCandidate,
    message: str,
) -> None:
    with pytest.raises(RunnerExecutionError, match=message):
        _financial_rows(payload, candidate)
