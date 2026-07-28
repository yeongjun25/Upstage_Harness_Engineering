from __future__ import annotations

import hashlib
from datetime import date, datetime
from pathlib import Path

import pytest

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.document_ai import document_cache_key
from signaldart.document_cache_prep import (
    DocumentCachePreparationError,
    prepare_document_cache,
)
from signaldart.handoff_adapter import (
    HandoffStagePlan,
    load_handoff_bundle,
)
from signaldart.schemas import (
    AnalysisScope,
    DocumentExtraction,
    DocumentOriginalReference,
    DocumentSnapshotField,
    ReplayCorrectionLink,
    ReplayStage,
)
from tests.test_handoff_adapter import (
    CB_ENDPOINT,
    CORP_CODES,
    DOCUMENT_ENDPOINT,
    LIST_ENDPOINT,
    _json_bytes,
    _source_entry,
    _write_handoff,
)


IDS = (
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
)


def _bundle(root: Path):
    entries: list[tuple[dict[str, object], bytes]] = []
    for corp_code in CORP_CODES:
        if corp_code == "00101044":
            rows = [
                {
                    "rcept_no": submission_id,
                    "corp_code": corp_code,
                    "corp_name": "에이프로젠바이오로직스",
                    "rcept_dt": submission_id[:8],
                    "report_nm": (
                        "주요사항보고서(전환사채권발행결정)"
                        if index == 0
                        else "[기재정정]주요사항보고서"
                        "(전환사채권발행결정)"
                    ),
                }
                for index, submission_id in enumerate(IDS)
            ]
            payload = {"status": "000", "list": rows}
        else:
            rows = []
            payload = {"status": "013", "message": "none"}
        data = _json_bytes(payload)
        entry = _source_entry(
            f"disclosures/{corp_code}-page-001.json",
            data,
            corp_code,
        )
        entry["endpoint"] = LIST_ENDPOINT
        entry["submission_ids"] = [
            row["rcept_no"] for row in rows
        ]
        entries.append((entry, data))

    cb_data = _json_bytes({"status": "013", "message": "none"})
    cb_entry = _source_entry(
        "cb/00101044-cvbdIsDecsn.json",
        cb_data,
        "00101044",
        role="cb_response",
    )
    cb_entry["endpoint"] = CB_ENDPOINT
    entries.append((cb_entry, cb_data))
    for submission_id in IDS:
        data = b"PK-source-" + submission_id.encode()
        entry = _source_entry(
            f"documents/{submission_id}.zip",
            data,
            "00101044",
            role="document",
        )
        entry["endpoint"] = DOCUMENT_ENDPOINT
        entry["submission_ids"] = [submission_id]
        entries.append((entry, data))
    _write_handoff(root, entries=entries)
    return load_handoff_bundle(root)


def _plan() -> HandoffStagePlan:
    return HandoffStagePlan(
        case_id="document-backed-chain",
        scope=AnalysisScope.WATCHLIST,
        watchlist_path="config/watchlist.csv",
        document_backed_submission_ids=IDS,
        correction_links=(
            ReplayCorrectionLink(
                original_submission_id=IDS[0],
                correction_submission_ids=IDS[1:],
            ),
        ),
        stages=(
            ReplayStage(
                name="T2",
                as_of_datetime=datetime.fromisoformat(
                    "2026-06-29T23:59:59+09:00"
                ),
                visible_submission_ids=IDS,
            ),
        ),
    )


class FakeExtractor:
    adapter_version = "upstage-document-parse-v2"
    network_capable = False

    def __init__(
        self,
        *,
        wrong_reference: bool = False,
        reference_date: date | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.wrong_reference = wrong_reference
        self.reference_date = reference_date

    def extract(self, request):
        self.calls.append(request.submission_id)
        reference = None
        if request.submission_id != IDS[0]:
            reference = DocumentOriginalReference(
                first_submission_date=(
                    date(2026, 5, 27)
                    if self.wrong_reference
                    else self.reference_date or date(2026, 5, 26)
                ),
                evidence_text="최초제출일 2026-05-26",
                source_page=None,
                source_section="정정신고 2번",
            )
        return DocumentExtraction(
            submission_id=request.submission_id,
            snapshot_fields=(
                DocumentSnapshotField(
                    field="bond_round",
                    value="20",
                    evidence_text="회차 20",
                    source_page=None,
                    source_section="사채 발행결정 본문",
                ),
                DocumentSnapshotField(
                    field="board_decision_date",
                    value=date(2026, 5, 26),
                    evidence_text="이사회결의일 2026-05-26",
                    source_page=None,
                    source_section="사채 발행결정 본문",
                ),
            ),
            original_reference=reference,
        )


def test_prepares_exact_chain_set_and_idempotently_reuses_cache(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path / "handoff")
    plan = _plan()
    cache_root = tmp_path / "cache"
    extractor = FakeExtractor()
    first_sources: list[tuple[str, str]] = []

    prepared_ids = prepare_document_cache(
        bundle,
        plan,
        cache_root,
        extractor,
        result_observer=lambda submission_id, source: first_sources.append(
            (submission_id, source)
        ),
    )
    assert prepared_ids == IDS
    assert extractor.calls == list(IDS)
    assert first_sources == [
        (submission_id, "live") for submission_id in IDS
    ]

    cache = ValidatedJsonCache(cache_root)
    for submission_id in IDS:
        source = bundle.file(f"documents/{submission_id}.zip")
        key = document_cache_key(
            source.data,
            "1.0",
            "upstage-document-parse-v2",
        )
        assert cache.cache_path(
            plan.case_id,
            "document_ai",
            key,
        ).is_file()

    second_sources: list[tuple[str, str]] = []
    assert prepare_document_cache(
        bundle,
        plan,
        cache_root,
        extractor,
        result_observer=lambda submission_id, source: second_sources.append(
            (submission_id, source)
        ),
    ) == IDS
    assert extractor.calls == list(IDS)
    assert second_sources == [
        (submission_id, "cache") for submission_id in IDS
    ]


def test_rejects_wrong_original_reference_and_missing_stable_key(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path / "handoff")
    with pytest.raises(
        DocumentCachePreparationError,
        match="original reference",
    ):
        prepare_document_cache(
            bundle,
            _plan(),
            tmp_path / "wrong",
            FakeExtractor(wrong_reference=True),
        )

    class MissingStableKey(FakeExtractor):
        def extract(self, request):
            value = super().extract(request)
            return value.model_copy(update={"snapshot_fields": ()})

    missing_cache_root = tmp_path / "missing"
    with pytest.raises(
        DocumentCachePreparationError,
        match="stable",
    ):
        prepare_document_cache(
            bundle,
            _plan(),
            missing_cache_root,
            MissingStableKey(),
        )
    assert not tuple(missing_cache_root.rglob("*.json"))


def test_accepts_first_submission_date_one_day_before_public_receipt(
    tmp_path: Path,
) -> None:
    prepared = prepare_document_cache(
        _bundle(tmp_path / "handoff"),
        _plan(),
        tmp_path / "cache",
        FakeExtractor(reference_date=date(2026, 5, 25)),
    )

    assert prepared == IDS


def test_rejects_live_extraction_when_cache_publication_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ValidatedJsonCache,
        "write",
        lambda *args, **kwargs: False,
    )
    extractor = FakeExtractor()

    with pytest.raises(
        DocumentCachePreparationError,
        match="cache publication",
    ):
        prepare_document_cache(
            _bundle(tmp_path / "handoff"),
            _plan(),
            tmp_path / "cache",
            extractor,
        )
    assert extractor.calls == [IDS[0]]


def test_retries_incomplete_live_extraction_before_publication(
    tmp_path: Path,
) -> None:
    class IncompleteThenComplete(FakeExtractor):
        def __init__(self) -> None:
            super().__init__()
            self.attempts: dict[str, int] = {}

        def extract(self, request):
            extraction = super().extract(request)
            attempt = self.attempts.get(request.submission_id, 0) + 1
            self.attempts[request.submission_id] = attempt
            if request.submission_id == IDS[2] and attempt == 1:
                return extraction.model_copy(update={"snapshot_fields": ()})
            return extraction

    extractor = IncompleteThenComplete()

    assert prepare_document_cache(
        _bundle(tmp_path / "handoff"),
        _plan(),
        tmp_path / "cache",
        extractor,
    ) == IDS
    assert extractor.attempts[IDS[2]] == 2
