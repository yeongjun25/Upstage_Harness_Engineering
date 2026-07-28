"""ORIGINAL:9.2,14 · DESIGN:4.1,6.3 — raw DART report filtering."""

from __future__ import annotations

from datetime import date

import pytest

from signaldart.disclosure_pipeline import (
    NormalizationError,
    build_disclosure_summary,
    normalize_report_name,
)
from signaldart.schemas import CorrectionKind


@pytest.mark.parametrize(
    ("raw_name", "is_correction", "kind"),
    [
        ("전환사채권발행결정", False, CorrectionKind.NONE),
        ("[기재정정]전환사채권발행결정", True, CorrectionKind.CONTENT),
        ("[첨부정정] 전환사채권 발행결정", True, CorrectionKind.ATTACHMENT),
        (" [정정] (전환사채권 발행결정) ", True, CorrectionKind.CORRECTION),
        ("[철회]전환사채권발행결정", True, CorrectionKind.WITHDRAWAL),
        ("［기재정정］전환사채권　발행결정", True, CorrectionKind.CONTENT),
    ],
)
def test_normalize_cb_report_variants(
    raw_name: str, is_correction: bool, kind: CorrectionKind
) -> None:
    result = normalize_report_name(raw_name)

    assert result is not None
    assert result.normalized_type == "convertible_bond_issuance_decision"
    assert result.is_correction is is_correction
    assert result.correction_kind is kind


@pytest.mark.parametrize(
    ("raw_name", "correction_kind"),
    [
        ("주요사항보고서(전환사채권발행결정)", CorrectionKind.NONE),
        (
            "[첨부추가]주요사항보고서(전환사채권발행결정)",
            CorrectionKind.NONE,
        ),
        (
            "[기재정정]주요사항보고서(전환사채권발행결정)",
            CorrectionKind.CONTENT,
        ),
    ],
)
def test_real_opendart_report_envelope_is_recognized(
    raw_name: str,
    correction_kind: CorrectionKind,
) -> None:
    """Removing exact OpenDART's envelope must not drop a real CB filing."""
    result = normalize_report_name(raw_name)

    assert result is not None
    assert result.correction_kind is correction_kind


def test_normalize_report_name_rejects_non_cb_without_fuzzy_matching() -> None:
    assert normalize_report_name("유상증자결정") is None
    assert normalize_report_name("전환사채권발행검토") is None


def test_build_disclosure_summary_converts_only_at_raw_boundary() -> None:
    result = build_disclosure_summary(
        {
            "rcept_no": "20260710000002",
            "corp_code": "00126380",
            "corp_name": "  Example   Corp  ",
            "rcept_dt": "20260710",
            "report_nm": "[기재정정] 전환사채권 발행결정",
        }
    )

    assert result is not None
    assert result.submission_id == "20260710000002"
    assert result.receipt_date == date(2026, 7, 10)
    assert result.corp_name == "Example Corp"
    assert result.correction_kind is CorrectionKind.CONTENT


def test_build_disclosure_summary_excludes_other_filings() -> None:
    assert (
        build_disclosure_summary(
            {
                "rcept_no": "20260710000002",
                "corp_code": "00126380",
                "corp_name": "Example Corp",
                "rcept_dt": "20260710",
                "report_nm": "유상증자결정",
            }
        )
        is None
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"corp_code": "00126380"},
        {
            "rcept_no": "20260710000002",
            "corp_code": "ABC",
            "corp_name": "Example Corp",
            "rcept_dt": "20260710",
            "report_nm": "전환사채권발행결정",
        },
        {
            "rcept_no": "20260710000002",
            "corp_code": "00126380",
            "corp_name": "Example Corp",
            "rcept_dt": "2026/99/10",
            "report_nm": "전환사채권발행결정",
        },
    ],
)
def test_build_disclosure_summary_raises_typed_error_for_invalid_raw_input(
    payload: dict[str, object],
) -> None:
    with pytest.raises(NormalizationError):
        build_disclosure_summary(payload)
