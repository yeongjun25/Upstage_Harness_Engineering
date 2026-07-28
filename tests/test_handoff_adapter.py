from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime
from pathlib import Path

import pytest
import yaml

import signaldart.handoff_adapter as handoff_adapter
from signaldart.ai_cache import ValidatedJsonCache, payload_sha256
from signaldart.handoff_adapter import (
    HandoffIntegrityError,
    HandoffStagePlan,
    HandoffValidationError,
    build_replay_case,
    load_handoff_bundle,
    load_stage_plan,
)
from signaldart.config import load_watchlist
from signaldart.document_cache_prep import prepare_document_cache
from signaldart.document_ai import document_cache_key
from signaldart.replay_loader import load_replay_case
from signaldart.runner import RunnerExecutionError, _financial_rows
from signaldart.schemas import (
    AnalysisScope,
    DocumentExtraction,
    DocumentSnapshotField,
    FinancialReportCandidate,
    ReplayCorrectionLink,
    ReplayStage,
    WarningCode,
)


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


def _document_backed_plan() -> HandoffStagePlan:
    return HandoffStagePlan(
        case_id="correction-case",
        scope=AnalysisScope.WATCHLIST,
        watchlist_path="config/watchlist.csv",
        document_backed_submission_ids=(
            "20260526000523",
            "20260602000430",
        ),
        correction_links=(
            ReplayCorrectionLink(
                original_submission_id="20260526000523",
                correction_submission_ids=("20260602000430",),
            ),
        ),
        stages=(
            ReplayStage(
                name="T1",
                as_of_datetime=datetime.fromisoformat(
                    "2026-05-26T23:59:59+09:00"
                ),
                visible_submission_ids=("20260526000523",),
            ),
            ReplayStage(
                name="T2",
                as_of_datetime=datetime.fromisoformat(
                    "2026-06-02T23:59:59+09:00"
                ),
                visible_submission_ids=(
                    "20260526000523",
                    "20260602000430",
                ),
            ),
        ),
    )


def test_stage_plan_accepts_explicit_document_backed_chain() -> None:
    plan = _document_backed_plan()
    assert plan.correction_links[0].original_submission_id == "20260526000523"


@pytest.mark.parametrize(
    "mutation",
    [
        "document_outside_visibility",
        "correction_outside_visibility",
        "duplicate_correction_link",
        "original_used_as_correction",
        "correction_before_original",
    ],
)
def test_stage_plan_rejects_invalid_document_backed_links(
    mutation: str,
) -> None:
    plan = _document_backed_plan()
    payload = plan.model_dump()
    if mutation == "document_outside_visibility":
        payload["document_backed_submission_ids"] += ("20260619000567",)
    elif mutation == "correction_outside_visibility":
        payload["correction_links"] = (
            ReplayCorrectionLink(
                original_submission_id="20260526000523",
                correction_submission_ids=("20260619000567",),
            ),
        )
    elif mutation == "duplicate_correction_link":
        payload["correction_links"] += payload["correction_links"]
    elif mutation == "original_used_as_correction":
        payload["correction_links"] = (
            ReplayCorrectionLink(
                original_submission_id="20260602000430",
                correction_submission_ids=("20260526000523",),
            ),
        )
    else:
        payload["stages"] = (
            ReplayStage(
                name="T1",
                as_of_datetime=datetime.fromisoformat(
                    "2026-05-26T23:59:59+09:00"
                ),
                visible_submission_ids=("20260602000430",),
            ),
            ReplayStage(
                name="T2",
                as_of_datetime=datetime.fromisoformat(
                    "2026-06-02T23:59:59+09:00"
                ),
                visible_submission_ids=(
                    "20260602000430",
                    "20260526000523",
                ),
            ),
        )
    with pytest.raises(Exception):
        HandoffStagePlan.model_validate(payload)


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


def test_pilot_scope_accepts_one_company_outside_active_watchlist(
    tmp_path: Path,
) -> None:
    corp_code = "00560122"
    submission_id = "20231201000005"
    payload = {
        "status": "000",
        "list": [
            {
                "rcept_no": submission_id,
                "corp_code": corp_code,
                "corp_name": "한울소재과학",
                "rcept_dt": "20231201",
                "report_nm": "주요사항보고서(전환사채권발행결정)",
            }
        ],
    }
    data = _json_bytes(payload)
    entry = _source_entry(
        "disclosures/20231201000005.json",
        data,
        corp_code,
    )
    entry["submission_ids"] = [submission_id]
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=[(entry, data)])
    bundle = load_handoff_bundle(source_root)
    watchlist = load_watchlist(ROOT / "config" / "watchlist.csv")

    handoff_adapter._validate_watchlist_scope(
        bundle,
        watchlist,
        AnalysisScope.PILOT,
    )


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


def _write_sparse_stage_plan(
    path: Path,
    *,
    declared: bool,
) -> None:
    document_ids = (
        'document_backed_submission_ids: ["20260701000001"]\n'
        if declared
        else ""
    )
    path.write_text(
        (
            "case_id: watchlist-8-sparse\n"
            "scope: watchlist_8_companies\n"
            "watchlist_path: config/watchlist.csv\n"
            "history_seed_submission_ids: []\n"
            f"{document_ids}"
            "correction_links: []\n"
            "stages:\n"
            "  - name: T1\n"
            '    as_of_datetime: "2026-07-01T18:00:00+09:00"\n'
            '    visible_submission_ids: ["20260701000001"]\n'
        ),
        encoding="utf-8",
    )


def _without_structured_row(
    submission_id: str,
    *,
    keep_document: bool = True,
) -> list[tuple[dict[str, object], bytes]]:
    result: list[tuple[dict[str, object], bytes]] = []
    for entry, data in _complete_source_entries():
        if entry["role"] == "document" and (
            submission_id in entry["submission_ids"]
        ) and not keep_document:
            continue
        if entry["role"] != "cb_response":
            result.append((entry, data))
            continue
        payload = json.loads(data)
        payload["list"] = [
            row
            for row in payload["list"]
            if row["rcept_no"] != submission_id
        ]
        changed = _json_bytes(payload)
        updated = dict(entry)
        updated["sha256"] = hashlib.sha256(changed).hexdigest()
        updated["submission_ids"] = [
            row["rcept_no"] for row in payload["list"]
        ]
        result.append((updated, changed))
    return result


class _SparseExtractor:
    adapter_version = "upstage-document-parse-v2"
    network_capable = False

    def extract(self, request):
        return DocumentExtraction(
            submission_id=request.submission_id,
            snapshot_fields=(
                DocumentSnapshotField(
                    field="bond_round",
                    value="3회",
                    evidence_text="회차 3회",
                    source_page=None,
                    source_section="본문",
                ),
                DocumentSnapshotField(
                    field="board_decision_date",
                    value=date(2026, 7, 1),
                    evidence_text="이사회결의일 2026-07-01",
                    source_page=None,
                    source_section="본문",
                ),
            ),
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


def test_explicit_document_backed_missing_cb_builds_sparse_snapshot(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "sparse-plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)
    output_root = tmp_path / "cases"

    source_bundle = load_handoff_bundle(source_root)
    stage_plan = load_stage_plan(plan_path)

    cache_root = tmp_path / "cache"
    prepare_document_cache(
        source_bundle,
        stage_plan,
        cache_root,
        _SparseExtractor(),
    )
    build_replay_case(
        source_bundle,
        stage_plan,
        load_watchlist(ROOT / "config" / "watchlist.csv"),
        output_root,
        preseeded_document_cache_root=cache_root,
    )
    bundle = load_replay_case(
        output_root,
        "watchlist-8-sparse",
        "T1",
    )

    snapshot = bundle.cb_records[0]
    assert snapshot.raw_values == {}
    assert snapshot.sources == {}
    assert not any(snapshot.field_presence.values())
    assert snapshot.warning_codes == [
        WarningCode.DOCUMENT_BACKED_SPARSE_INPUT
    ]
    document = source_bundle.file("documents/20260701000001.zip")
    key = document_cache_key(
        document.data,
        "1.0",
        "upstage-document-parse-v2",
    )
    expected_cache_path = f"ai_cache/document_ai/{key}.json"
    assert expected_cache_path in {
        item.path for item in bundle.manifest.files
    }
    assert {
        artifact.relative_path
        for artifact in bundle.runtime_artifacts
        if artifact.role == "preseeded_ai_cache"
    } == {expected_cache_path}


def test_replay_staging_prefix_stays_short_for_windows_cache_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "sparse-plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)
    source_bundle = load_handoff_bundle(source_root)
    stage_plan = load_stage_plan(plan_path)
    cache_root = tmp_path / "cache"
    prepare_document_cache(
        source_bundle,
        stage_plan,
        cache_root,
        _SparseExtractor(),
    )
    document = source_bundle.file("documents/20260701000001.zip")
    key = document_cache_key(
        document.data,
        "1.0",
        "upstage-document-parse-v2",
    )
    relative_cache_path = (
        Path(stage_plan.case_id)
        / "ai_cache"
        / "document_ai"
        / f"{key}.json"
    )
    desired_final_cache_path_length = 248
    desired_output_root_length = (
        desired_final_cache_path_length
        - len(os.fspath(relative_cache_path))
        - 1
    )
    padding_length = (
        desired_output_root_length
        - len(os.fspath(tmp_path))
        - 1
    )
    if padding_length < 1:
        pytest.skip("pytest temporary root is too long for this boundary test")
    output_root = tmp_path / ("x" * padding_length)
    final_cache_path = output_root / relative_cache_path
    assert len(os.fspath(final_cache_path)) == desired_final_cache_path_length
    original_mkdtemp = handoff_adapter.tempfile.mkdtemp
    prefixes: list[str] = []
    staging_parents: list[Path] = []

    def record_mkdtemp(*args, **kwargs):
        prefixes.append(kwargs["prefix"])
        staging_parent = Path(original_mkdtemp(*args, **kwargs))
        staging_parents.append(staging_parent)
        return os.fspath(staging_parent)

    monkeypatch.setattr(
        handoff_adapter.tempfile,
        "mkdtemp",
        record_mkdtemp,
    )
    build_replay_case(
        source_bundle,
        stage_plan,
        load_watchlist(ROOT / "config" / "watchlist.csv"),
        output_root,
        preseeded_document_cache_root=cache_root,
    )

    assert prefixes == [".s-"]
    assert len(
        os.fspath(
            staging_parents[0]
            / stage_plan.case_id
            / "ai_cache"
            / "document_ai"
            / f"{key}.json"
        )
    ) < 260
    assert final_cache_path.is_file()
    assert load_replay_case(
        output_root,
        stage_plan.case_id,
        "T1",
    ).manifest.case_id == stage_plan.case_id


def test_missing_cb_without_document_declaration_fails(tmp_path: Path) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=False)

    with pytest.raises(HandoffValidationError, match="missing CB"):
        build_replay_case(
            load_handoff_bundle(source_root),
            load_stage_plan(plan_path),
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            tmp_path / "cases",
        )


def test_document_backed_declaration_without_document_fails(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row(
            "20260701000001",
            keep_document=False,
        ),
    )
    plan_path = tmp_path / "plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)

    with pytest.raises(HandoffValidationError, match="document"):
        build_replay_case(
            load_handoff_bundle(source_root),
            load_stage_plan(plan_path),
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            tmp_path / "cases",
        )


def test_document_backed_plan_requires_preseeded_cache_root(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)

    with pytest.raises(HandoffValidationError, match="preseeded"):
        build_replay_case(
            load_handoff_bundle(source_root),
            load_stage_plan(plan_path),
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            tmp_path / "cases",
        )


@pytest.mark.parametrize(
    "mutation",
    ["missing", "corrupt", "wrong_submission", "wrong_schema", "wrong_adapter"],
)
def test_document_cache_seed_rejects_invalid_exact_record(
    tmp_path: Path,
    mutation: str,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)
    bundle = load_handoff_bundle(source_root)
    plan = load_stage_plan(plan_path)
    cache_root = tmp_path / "cache"
    prepare_document_cache(
        bundle,
        plan,
        cache_root,
        _SparseExtractor(),
    )
    source = bundle.file("documents/20260701000001.zip")
    key = document_cache_key(
        source.data,
        "1.0",
        "upstage-document-parse-v2",
    )
    path = ValidatedJsonCache(cache_root).cache_path(
        plan.case_id,
        "document_ai",
        key,
    )
    if mutation == "missing":
        path.unlink()
    elif mutation == "corrupt":
        path.write_text("{not-json", encoding="utf-8")
    else:
        record = json.loads(path.read_text(encoding="utf-8"))
        if mutation == "wrong_submission":
            record["payload"]["submission_id"] = "20260710000002"
            record["payload_sha256"] = payload_sha256(record["payload"])
        elif mutation == "wrong_schema":
            record["schema_version"] = "2.0"
        else:
            record["adapter_version"] = "wrong-adapter"
        path.write_text(
            json.dumps(record, ensure_ascii=False),
            encoding="utf-8",
        )

    with pytest.raises(HandoffValidationError, match="cache record"):
        build_replay_case(
            bundle,
            plan,
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            tmp_path / "cases",
            preseeded_document_cache_root=cache_root,
        )


def test_document_cache_seed_rejects_symlinked_record(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(
        source_root,
        entries=_without_structured_row("20260701000001"),
    )
    plan_path = tmp_path / "plan.yaml"
    _write_sparse_stage_plan(plan_path, declared=True)
    bundle = load_handoff_bundle(source_root)
    plan = load_stage_plan(plan_path)
    cache_root = tmp_path / "cache"
    prepare_document_cache(
        bundle,
        plan,
        cache_root,
        _SparseExtractor(),
    )
    source = bundle.file("documents/20260701000001.zip")
    key = document_cache_key(
        source.data,
        "1.0",
        "upstage-document-parse-v2",
    )
    path = ValidatedJsonCache(cache_root).cache_path(
        plan.case_id,
        "document_ai",
        key,
    )
    outside = tmp_path / "outside.json"
    outside.write_bytes(path.read_bytes())
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are unavailable")

    with pytest.raises(HandoffValidationError, match="unsafe"):
        build_replay_case(
            bundle,
            plan,
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            tmp_path / "cases",
            preseeded_document_cache_root=cache_root,
        )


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


def test_promotion_does_not_replace_concurrently_created_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "handoff"
    _write_handoff(source_root, entries=_complete_source_entries())
    plan_path = tmp_path / "stage-plan.yaml"
    _write_stage_plan(plan_path)
    output_root = tmp_path / "replay" / "cases"
    final_case = output_root / "watchlist-8-cb"
    original_load = handoff_adapter.load_replay_case

    def load_and_create_destination(root, case_id, stage):
        bundle = original_load(root, case_id, stage)
        if stage == "T2":
            final_case.mkdir()
        return bundle

    monkeypatch.setattr(
        handoff_adapter,
        "load_replay_case",
        load_and_create_destination,
    )

    with pytest.raises(FileExistsError):
        build_replay_case(
            load_handoff_bundle(source_root),
            load_stage_plan(plan_path),
            load_watchlist(ROOT / "config" / "watchlist.csv"),
            output_root,
        )

    assert final_case.is_dir()
    assert not tuple(final_case.iterdir())
    assert not list(output_root.glob(".s-*"))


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
    assert not list(output_root.glob(".s-*"))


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
