"""ORIGINAL:13.2,14 · DESIGN:6.4,6.10 — version-bound CB snapshots."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from signaldart.disclosure_pipeline import (
    NormalizationError,
    SourceVersionError,
    build_cb_snapshot,
    build_disclosure_summary,
    parse_date,
    parse_decimal,
    parse_krw,
)
from signaldart.schemas import F5_CANONICAL_PATHS, WarningCode


def disclosure_factory(**overrides: object):
    payload: dict[str, object] = {
        "rcept_no": "20260710000002",
        "corp_code": "00126380",
        "corp_name": "Example Corp",
        "rcept_dt": "20260710",
        "report_nm": "[기재정정]전환사채권발행결정",
    }
    payload.update(overrides)
    result = build_disclosure_summary(payload)
    assert result is not None
    return result


def cb_row_factory(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "rcept_no": "20260710000002",
        "corp_code": "00126380",
        "bd_tm": " 3회 ",
        "bd_knd": " 무기명식 이권부 무보증 사모 전환사채 ",
        "bd_fta": "15,000,000,000",
        "fdpp_fclt": "1,000,000,000",
        "fdpp_bsninh": "2,000,000,000",
        "fdpp_op": "3,000,000,000",
        "fdpp_dtrp": "4,000,000,000",
        "fdpp_ocsa": "5,000,000,000",
        "fdpp_etc": "0",
        "bd_intr_ex": "1.25%",
        "bd_intr_sf": "3.50%",
        "bd_mtd": "2031.07.20",
        "cv_prc": "5,000",
        "cvrqpd_bgd": "2027-07-20",
        "cvrqpd_edd": "2031-06-20",
        "pymd": "20260720",
        "bddd": "2026.07.09",
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("15,000,000,000", 15_000_000_000), ("-", None), ("", None), (0, 0)],
)
def test_parse_krw(raw: object, expected: int | None) -> None:
    assert parse_krw(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1.25%", Decimal("1.25")), ("-", None), ("", None)],
)
def test_parse_decimal(raw: object, expected: Decimal | None) -> None:
    assert parse_decimal(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("20260720", date(2026, 7, 20)), ("2026.07.20", date(2026, 7, 20)), ("미정", None)],
)
def test_parse_date(raw: object, expected: date | None) -> None:
    assert parse_date(raw) == expected


@pytest.mark.parametrize("parser, raw", [(parse_krw, True), (parse_krw, "1.5"), (parse_decimal, True), (parse_date, "2026-13-20")])
def test_parsers_reject_invalid_values(parser, raw: object) -> None:
    with pytest.raises(NormalizationError):
        parser(raw)


def test_snapshot_rejects_structured_row_for_another_submission() -> None:
    with pytest.raises(SourceVersionError):
        build_cb_snapshot(cb_row_factory(rcept_no="20260701000001"), disclosure_factory())


def test_snapshot_rejects_structured_row_for_another_company() -> None:
    with pytest.raises(SourceVersionError):
        build_cb_snapshot(cb_row_factory(corp_code="00234567"), disclosure_factory())


def test_document_backed_sparse_snapshot_retains_only_identity_and_warning() -> None:
    snapshot = build_cb_snapshot(
        {
            "rcept_no": "20260710000002",
            "corp_code": "00126380",
        },
        disclosure_factory(),
        document_backed_sparse=True,
    )

    assert snapshot.submission_id == "20260710000002"
    assert snapshot.raw_values == {}
    assert snapshot.sources == {}
    assert not any(snapshot.field_presence.values())
    assert snapshot.warning_codes == [
        WarningCode.DOCUMENT_BACKED_SPARSE_INPUT
    ]


def test_snapshot_normalizes_exact_mapping_and_version_bound_sources() -> None:
    snapshot = build_cb_snapshot(cb_row_factory(), disclosure_factory())

    assert snapshot.bond_round == "3회"
    assert snapshot.amount_krw == 15_000_000_000
    assert snapshot.use_of_proceeds.operating_krw == 3_000_000_000
    assert snapshot.coupon_rate_pct == Decimal("1.25")
    assert snapshot.payment_date == date(2026, 7, 20)
    assert snapshot.raw_values["amount_krw"] == "15,000,000,000"
    assert set(snapshot.field_presence) == F5_CANONICAL_PATHS
    assert set(snapshot.sources) == {
        path for path, present in snapshot.field_presence.items() if present
    }
    assert all(source.source_submission_id == snapshot.submission_id for source in snapshot.sources.values())
    assert snapshot.sources["amount_krw"].source_path == "cvbdIsDecsn.bd_fta"


def test_zero_blank_and_absent_are_not_conflated() -> None:
    row = cb_row_factory(fdpp_op="0", fdpp_etc="")
    del row["fdpp_fclt"]
    snapshot = build_cb_snapshot(row, disclosure_factory())

    assert snapshot.use_of_proceeds.operating_krw == 0
    assert snapshot.field_presence["use_of_proceeds.operating_krw"] is True
    assert snapshot.use_of_proceeds.other_krw is None
    assert snapshot.field_presence["use_of_proceeds.other_krw"] is False
    assert snapshot.field_presence["use_of_proceeds.facility_krw"] is False
    assert snapshot.raw_values["use_of_proceeds.other_krw"] == ""
    assert "use_of_proceeds.other_krw" not in snapshot.sources
    assert "use_of_proceeds.facility_krw" not in snapshot.raw_values


def test_purpose_sum_mismatch_warns_only_when_all_six_values_are_present() -> None:
    mismatch = build_cb_snapshot(cb_row_factory(fdpp_etc="1"), disclosure_factory())
    incomplete = cb_row_factory(fdpp_etc="1")
    del incomplete["fdpp_fclt"]
    no_comparison = build_cb_snapshot(incomplete, disclosure_factory())

    assert mismatch.warning_codes == [WarningCode.PURPOSE_SUM_MISMATCH]
    assert no_comparison.warning_codes == []


def test_structured_endpoint_does_not_invent_document_only_values() -> None:
    snapshot = build_cb_snapshot(cb_row_factory(), disclosure_factory())

    for path in (
        "counterparty_entity",
        "counterparty_metadata",
        "repayment_method",
        "put_option",
        "call_option",
        "collateral.exists",
        "status",
    ):
        assert snapshot.field_presence[path] is False
        assert path not in snapshot.sources
    assert snapshot.collateral is None
    assert snapshot.status is None


def test_correction_snapshot_does_not_inherit_missing_prior_values() -> None:
    original = build_cb_snapshot(cb_row_factory(rcept_no="20260701000001"), disclosure_factory(
        rcept_no="20260701000001", rcept_dt="20260701", report_nm="전환사채권발행결정"
    ))
    correction_row = cb_row_factory(rcept_no="20260710000002")
    del correction_row["cv_prc"]
    correction = build_cb_snapshot(correction_row, disclosure_factory())

    assert original.conversion_price_krw == 5_000
    assert correction.conversion_price_krw is None
    assert correction.field_presence["conversion_price_krw"] is False
    assert "conversion_price_krw" not in correction.sources
