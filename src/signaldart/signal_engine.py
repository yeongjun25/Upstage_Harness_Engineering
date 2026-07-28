"""Deterministic F1--F5 calculation and correction comparison rules."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from .evidence import (
    EvidenceBuilder,
    validate_evidence_coverage,
    validate_f5_change_evidence_coverage,
)
from .schemas import (
    AnalysisContext,
    AnalysisResult,
    CANONICAL_CHANGE_DIMENSIONS,
    CBEvent,
    CBSubmissionSnapshot,
    ChangeDimension,
    CorrectionChangeVector,
    DataQuality,
    DimensionFlags,
    EvidenceDraft,
    EvaluationStatus,
    EventStatus,
    FieldChange,
    OcfStatus,
    ReviewPriority,
    SignalConfig,
    SignalEvaluation,
    WarningCode,
)


_PURPOSE_FIELDS = tuple(
    path for path, dimension in sorted(CANONICAL_CHANGE_DIMENSIONS.items())
    if dimension is ChangeDimension.PURPOSE
)
_METADATA_ROOT = "counterparty_metadata"
_QUALITY_WARNINGS = frozenset(
    {
        WarningCode.CFS_NOT_FOUND,
        WarningCode.REQUIRED_ACCOUNT_NOT_FOUND,
        WarningCode.UNMATCHED_CORRECTION,
        WarningCode.STRUCTURED_DOCUMENT_CONFLICT,
        WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE,
        WarningCode.AS_OF_FINANCIAL_NOT_FOUND,
        WarningCode.EQUITY_NON_POSITIVE,
        WarningCode.ASSETS_NON_POSITIVE,
        WarningCode.PURPOSE_SUM_MISMATCH,
        WarningCode.UNSUPPORTED_CURRENCY,
    }
)


def _value(snapshot: CBSubmissionSnapshot, path: str) -> Any:
    value: Any = snapshot
    for segment in path.split("."):
        value = getattr(value, segment) if value is not None else None
    return value


def _is_comparable(snapshot: CBSubmissionSnapshot, path: str) -> bool:
    return (
        snapshot.field_presence.get(path, False)
        and path not in {conflict.field_path for conflict in snapshot.conflicts}
        and _value(snapshot, path) is not None
        and not (
            path in snapshot.raw_values
            and snapshot.raw_values[path] is None
        )
    )


def _source_id(
    evidence: EvidenceBuilder, claim: str, field: str
) -> str | None:
    for record in evidence.records:
        if record.claim_code == claim and record.field_or_account == field:
            return record.evidence_id
    return None


def _draft(
    run_id: str,
    snapshot: CBSubmissionSnapshot,
    event_id: str,
    claim_code: str,
    field: str,
    *,
    formula: str,
    result: Any,
) -> EvidenceDraft:
    return EvidenceDraft(
        run_id=run_id,
        corp_code=snapshot.corp_code,
        event_id=event_id,
        submission_id=snapshot.submission_id,
        claim_code=claim_code,
        source_type="deterministic_rule",
        source_submission_id=snapshot.submission_id,
        field_or_account=field,
        normalized_value=None,
        formula=formula,
        result=result,
    )


def _calc(
    evidence: EvidenceBuilder,
    snapshot: CBSubmissionSnapshot,
    event_id: str,
    claim: str,
    field: str,
    formula: str,
    result: Any,
    parents: list[str],
) -> str | None:
    if not parents:
        return None
    draft = _draft(
        evidence.run_id,
        snapshot,
        event_id,
        claim,
        field,
        formula=formula,
        result=result,
    )
    return evidence.add_calculation(draft, tuple(parents)).evidence_id


def _direction(path: str, before: Any, after: Any) -> tuple[str | None, int | None]:
    if path in {"payment_date", "board_decision_date", "maturity_date", "conversion_start_date", "conversion_end_date"}:
        assert isinstance(before, date) and isinstance(after, date)
        delta = (after - before).days
        return ("delayed" if delta > 0 else "advanced", delta)
    if path == "status" and after is EventStatus.WITHDRAWN:
        return "withdrawn", None
    if path == "status" and after is EventStatus.CANCELLED:
        return "cancelled", None
    if (
        isinstance(before, (int, Decimal))
        and isinstance(after, (int, Decimal))
        and not isinstance(before, bool)
        and not isinstance(after, bool)
    ):
        return ("increase" if after > before else "decrease", None)
    return "changed", None


def _purpose_complete(snapshot: CBSubmissionSnapshot) -> bool:
    return all(_is_comparable(snapshot, field) for field in _PURPOSE_FIELDS)


def _purpose_total(snapshot: CBSubmissionSnapshot) -> int:
    return sum(int(_value(snapshot, field)) for field in _PURPOSE_FIELDS)


def _purpose_material(
    path: str, before: Any, after: Any, previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot, config: SignalConfig,
) -> bool:
    if before == 0 and after > 0 or before > 0 and after == 0:
        return True
    if WarningCode.PURPOSE_SUM_MISMATCH in (
        set(previous.warning_codes) | set(current.warning_codes)
    ):
        return False
    if not (_purpose_complete(previous) and _purpose_complete(current)):
        return False
    old_total, new_total = _purpose_total(previous), _purpose_total(current)
    if old_total <= 0 or new_total <= 0:
        return False
    before_share = Decimal(before) / Decimal(old_total) * Decimal("100")
    after_share = Decimal(after) / Decimal(new_total) * Decimal("100")
    return abs(after_share - before_share) >= config.f5_purpose_reallocation_pct


def _purpose_share_delta(
    path: str,
    previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot,
) -> Decimal | None:
    if WarningCode.PURPOSE_SUM_MISMATCH in (
        set(previous.warning_codes) | set(current.warning_codes)
    ):
        return None
    if not (_purpose_complete(previous) and _purpose_complete(current)):
        return None
    old_total, new_total = _purpose_total(previous), _purpose_total(current)
    if old_total <= 0 or new_total <= 0:
        return None
    before = Decimal(_value(previous, path)) / Decimal(old_total) * Decimal("100")
    after = Decimal(_value(current, path)) / Decimal(new_total) * Decimal("100")
    return after - before


def _material(
    path: str, before: Any, after: Any, previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot, config: SignalConfig,
) -> bool:
    if path == "amount_krw":
        absolute = abs(int(after) - int(before))
        relative = None if before == 0 else Decimal(absolute) / abs(Decimal(before)) * Decimal("100")
        return absolute >= config.f5_amount_change_krw or (
            relative is not None and relative >= config.f5_amount_change_pct
        )
    if path == "payment_date":
        return abs((after - before).days) >= config.f5_payment_date_abs_change_days
    if path in _PURPOSE_FIELDS:
        return _purpose_material(path, before, after, previous, current, config)
    if path == "maturity_date":
        return config.f5_detect_maturity_change
    if path in {"conversion_start_date", "conversion_end_date"}:
        return config.f5_detect_conversion_period_change
    if path in {"repayment_method", "put_option", "call_option"}:
        return config.f5_detect_option_change
    if path == "counterparty_entity":
        return config.f5_detect_counterparty_entity_change
    if path.startswith("collateral."):
        return path != "collateral.change_reason" and config.f5_detect_collateral_change
    if path == "status":
        return after in {EventStatus.WITHDRAWN, EventStatus.CANCELLED} and config.f5_detect_withdrawal_or_cancellation
    return False


def _metadata_pairs(before: Any, after: Any, prefix: str = "") -> list[tuple[str, Any, Any]]:
    if isinstance(before, dict) and isinstance(after, dict):
        pairs: list[tuple[str, Any, Any]] = []
        for key in sorted(set(before) | set(after)):
            pairs.extend(_metadata_pairs(before.get(key), after.get(key), f"{prefix}.{key}"))
        return pairs
    return [] if before == after else [(prefix.lstrip("."), before, after)]


def _diff_formula_and_result(
    path: str,
    before: Any,
    after: Any,
    *,
    delta_days: int | None,
    absolute_change_krw: int | None,
    relative_change_pct: Decimal | None,
    material: bool,
    previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot,
) -> tuple[str, dict[str, Any]]:
    if path == "amount_krw":
        return (
            "signed_change_krw = after - before; absolute_change_krw = "
            "abs(signed_change_krw); relative_change_pct = "
            "absolute_change_krw / abs(before) * 100 when before != 0",
            {
                "signed_change_krw": int(after) - int(before),
                "absolute_change_krw": absolute_change_krw,
                "relative_change_pct": (
                    str(relative_change_pct)
                    if relative_change_pct is not None
                    else None
                ),
                "material": material,
            },
        )
    if isinstance(before, date) and isinstance(after, date):
        return (
            "delta_days = (after_date - before_date).days",
            {"delta_days": delta_days, "material": material},
        )
    if path in _PURPOSE_FIELDS:
        share_delta = _purpose_share_delta(path, previous, current)
        return (
            "signed_change_krw = after - before; share_delta_pp = "
            "after_share_pct - before_share_pct when complete and trustworthy",
            {
                "signed_change_krw": int(after) - int(before),
                "share_delta_pp": str(share_delta) if share_delta is not None else None,
                "material": material,
            },
        )
    return (
        "normalized_after != normalized_before",
        {"changed": True, "material": material},
    )


def _registered_status_roots(
    evidence: EvidenceBuilder,
    source_ids: tuple[str, ...],
    *,
    event_id: str,
    event: CBEvent,
    previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot,
    previous_status: EventStatus,
    current_status: EventStatus,
) -> tuple[str, str]:
    records = {record.evidence_id: record for record in evidence.records}
    if (
        len(source_ids) != 2
        or len(set(source_ids)) != 2
        or any(evidence_id not in records for evidence_id in source_ids)
    ):
        raise ValueError(
            "event status transition requires two distinct registered source roots"
        )
    if (
        event.event_id != event_id
        or event.corp_code != previous.corp_code
        or current.corp_code != previous.corp_code
        or event.latest_snapshot != current
        or len(event.snapshot_history) < 2
        or event.snapshot_history[-2] != previous
        or event.status != current_status
        or (
            _is_comparable(previous, "status")
            and previous.status != previous_status
        )
        or (
            _is_comparable(current, "status")
            and current.status != current_status
        )
    ):
        raise ValueError(
            "event status transition must match the event and adjacent snapshots"
        )

    expected = {
        "F5_BEFORE:status": (
            previous.submission_id,
            "event_registry",
            previous_status,
        ),
        "F5_AFTER:status": (
            current.submission_id,
            "disclosure_registry",
            current_status,
        ),
    }
    matched: dict[str, str] = {}
    for evidence_id in source_ids:
        record = records[evidence_id]
        root_expectation = expected.get(record.claim_code)
        if root_expectation is None:
            raise ValueError(
                "event status transition roots must be before/after status sources"
            )
        submission_id, source_type, status = root_expectation
        if (
            record.evidence_phase != "source"
            or record.run_id != evidence.run_id
            or record.event_id != event_id
            or record.corp_code != event.corp_code
            or record.submission_id != submission_id
            or record.source_type != source_type
            or record.source_submission_id != submission_id
            or record.field_or_account != "status"
            or record.normalized_value != status.value
            or (
                record.result is not None
                and record.result != status.value
            )
        ):
            raise ValueError(
                "event status transition root identity or value does not match"
            )
        matched[record.claim_code] = evidence_id
    if set(matched) != set(expected):
        raise ValueError(
            "event status transition roots must contain one before and one after source"
        )
    return matched["F5_BEFORE:status"], matched["F5_AFTER:status"]


def build_change_vector(
    event_id: str,
    previous: CBSubmissionSnapshot,
    current: CBSubmissionSnapshot,
    evidence: EvidenceBuilder,
    config: SignalConfig,
    *,
    previous_event_status: EventStatus | None = None,
    current_event_status: EventStatus | None = None,
    event_status_source_ids: tuple[str, ...] = (),
    event: CBEvent | None = None,
) -> CorrectionChangeVector:
    """Compare immediate submission versions in a canonical stable order."""
    changes: list[FieldChange] = []
    explicit_status = (
        previous_event_status is not None or current_event_status is not None
    )
    if explicit_status and (
        previous_event_status is None
        or current_event_status is None
        or not event_status_source_ids
        or event is None
    ):
        raise ValueError(
            "explicit event status transition requires both statuses, source roots, and event"
        )
    status_roots = (
        _registered_status_roots(
            evidence,
            event_status_source_ids,
            event_id=event_id,
            event=event,
            previous=previous,
            current=current,
            previous_status=previous_event_status,
            current_status=current_event_status,
        )
        if explicit_status
        else ()
    )
    paths = sorted(
        path
        for path in CANONICAL_CHANGE_DIMENSIONS
        if path != _METADATA_ROOT and not (explicit_status and path == "status")
    )
    incomplete: set[str] = set()
    for path in paths:
        previous_comparable = _is_comparable(previous, path)
        current_comparable = _is_comparable(current, path)
        previous_conflict = path in {
            conflict.field_path for conflict in previous.conflicts
        }
        current_conflict = path in {
            conflict.field_path for conflict in current.conflicts
        }
        if not (previous_comparable and current_comparable):
            if (
                previous_comparable != current_comparable
                or previous.field_presence[path] != current.field_presence[path]
                or previous_conflict
                or current_conflict
            ):
                incomplete.add(path)
            continue
        before, after = _value(previous, path), _value(current, path)
        if before == after:
            continue
        direction, delta_days = _direction(path, before, after)
        absolute = abs(int(after) - int(before)) if path.endswith("_krw") else None
        relative = (
            Decimal(abs(int(after) - int(before))) / abs(Decimal(before)) * Decimal("100")
            if path == "amount_krw" and before != 0 else None
        )
        material = _material(path, before, after, previous, current, config)
        source_ids = [
            item for item in (
                _source_id(evidence, f"F5_BEFORE:{path}", path),
                _source_id(evidence, f"F5_AFTER:{path}", path),
            ) if item is not None
        ]
        formula, result = _diff_formula_and_result(
            path,
            before,
            after,
            delta_days=delta_days,
            absolute_change_krw=absolute,
            relative_change_pct=relative,
            material=material,
            previous=previous,
            current=current,
        )
        diff_id = _calc(
            evidence,
            current,
            event_id,
            "F5_DIFF",
            path,
            formula,
            result,
            source_ids,
        )
        ids = sorted(source_ids + ([diff_id] if diff_id else []))
        changes.append(FieldChange(
            dimension=CANONICAL_CHANGE_DIMENSIONS[path], field=path, before=before,
            after=after, direction=direction, delta_days=delta_days,
            absolute_change_krw=absolute, relative_change_pct=relative,
            material=material, evidence_ids=ids,
        ))
    purpose_changes = [
        change for change in changes if change.field in _PURPOSE_FIELDS
    ]
    if purpose_changes:
        incomplete_purpose_fields = {
            field
            for field in _PURPOSE_FIELDS
            if not (
                _is_comparable(previous, field)
                and _is_comparable(current, field)
            )
        }
        if incomplete_purpose_fields:
            incomplete.update(incomplete_purpose_fields)
        elif (
            _purpose_total(previous) <= 0
            or _purpose_total(current) <= 0
        ):
            incomplete.update(change.field for change in purpose_changes)
    if WarningCode.PURPOSE_SUM_MISMATCH in (
        set(previous.warning_codes) | set(current.warning_codes)
    ):
        incomplete.update(
            change.field for change in changes if change.field in _PURPOSE_FIELDS
        )
    if _is_comparable(previous, _METADATA_ROOT) and _is_comparable(current, _METADATA_ROOT):
        before_root, after_root = previous.counterparty_metadata, current.counterparty_metadata
        root_sources = [
            item for item in (
                _source_id(evidence, f"F5_BEFORE:{_METADATA_ROOT}", _METADATA_ROOT),
                _source_id(evidence, f"F5_AFTER:{_METADATA_ROOT}", _METADATA_ROOT),
            ) if item is not None
        ]
        for suffix, before, after in _metadata_pairs(before_root, after_root):
            field = f"{_METADATA_ROOT}.{suffix}"
            diff_id = _calc(
                evidence,
                current,
                event_id,
                "F5_DIFF",
                field,
                "normalized_after != normalized_before",
                {"changed": True, "material": False},
                root_sources,
            )
            changes.append(FieldChange(
                dimension=ChangeDimension.COUNTERPARTY, field=field, before=before, after=after,
                direction="changed", material=False,
                evidence_ids=sorted(root_sources + ([diff_id] if diff_id else [])),
            ))
    elif (
        _is_comparable(previous, _METADATA_ROOT)
        != _is_comparable(current, _METADATA_ROOT)
        or previous.field_presence[_METADATA_ROOT]
        != current.field_presence[_METADATA_ROOT]
        or any(
            conflict.field_path == _METADATA_ROOT
            for conflict in previous.conflicts + current.conflicts
        )
    ):
        incomplete.add(_METADATA_ROOT)
    if (
        explicit_status
        and previous_event_status != current_event_status
    ):
        assert previous_event_status is not None
        assert current_event_status is not None
        direction, _ = _direction(
            "status", previous_event_status, current_event_status
        )
        material = _material(
            "status",
            previous_event_status,
            current_event_status,
            previous,
            current,
            config,
        )
        formula, result = _diff_formula_and_result(
            "status",
            previous_event_status,
            current_event_status,
            delta_days=None,
            absolute_change_krw=None,
            relative_change_pct=None,
            material=material,
            previous=previous,
            current=current,
        )
        diff_id = _calc(
            evidence,
            current,
            event_id,
            "F5_DIFF",
            "status",
            formula,
            result,
            list(status_roots),
        )
        changes.append(
            FieldChange(
                dimension=ChangeDimension.MATURITY_AND_OPTIONS,
                field="status",
                before=previous_event_status,
                after=current_event_status,
                direction=direction,
                material=material,
                evidence_ids=sorted(
                    list(status_roots) + ([diff_id] if diff_id else [])
                ),
            )
        )
    changes.sort(key=lambda item: item.field)
    ordinary = [change for change in changes if not change.field.startswith(f"{_METADATA_ROOT}.")]
    active = {change.dimension for change in ordinary}
    flags = DimensionFlags(**{dimension.value: dimension in active for dimension in ChangeDimension})
    return CorrectionChangeVector(
        event_id=event_id, from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id, changes=changes,
        incomplete_comparison_fields=sorted(incomplete),
        dimension_flags=flags, counterparty_metadata_changed=any(
            change.field.startswith(f"{_METADATA_ROOT}.") for change in changes
        ), changed_dimension_count=len(active),
        evidence_ids=sorted({evidence_id for change in changes for evidence_id in change.evidence_ids}),
    )


def _signal(code: str, status: EvaluationStatus, *, value: Any = None, threshold: Any = None, formula: str | None = None, evidence_ids: list[str] | None = None) -> SignalEvaluation:
    return SignalEvaluation(code=code, evaluation_status=status, value=value, threshold=threshold, formula=formula, evidence_ids=sorted(set(evidence_ids or [])))


def _source(evidence: EvidenceBuilder, claim: str) -> str | None:
    return next((record.evidence_id for record in evidence.records if record.claim_code == claim), None)


def evaluate_signals(context: AnalysisContext, evidence: EvidenceBuilder, config: SignalConfig) -> AnalysisResult:
    """Evaluate all five signal codes with deterministic source-rooted evidence."""
    current = context.current_snapshot
    warnings = set(context.warning_codes) | set(current.warning_codes)
    if context.previous_snapshot is not None:
        warnings.update(context.previous_snapshot.warning_codes)
    if context.financial_snapshot is not None:
        warnings.update(context.financial_snapshot.warnings)
    signals: list[SignalEvaluation] = []

    if not context.f1_history_complete:
        signals.append(_signal("F1", EvaluationStatus.NOT_EVALUATED, threshold=config.f1_repeated_cb_event_count))
    else:
        parents = [
            record.evidence_id
            for record in evidence.records
            if record.claim_code in {"F1_EVENT", "F1_WINDOW"}
        ]
        calc = _calc(evidence, current, context.event.event_id, "F1_COUNT", "recent_event_count", "count(distinct original event_id)", context.recent_event_count, parents)
        status = EvaluationStatus.TRIGGERED if context.recent_event_count >= config.f1_repeated_cb_event_count else EvaluationStatus.NOT_TRIGGERED
        signals.append(_signal("F1", status, value=context.recent_event_count, threshold=config.f1_repeated_cb_event_count, formula="count(distinct original event_id)", evidence_ids=[calc] if calc else []))

    financial = context.financial_snapshot
    amount_source, assets_source = _source(evidence, "F2_NUMERATOR"), _source(evidence, "F2_DENOMINATOR")
    if financial is None or current.amount_krw is None or financial.assets_current is None:
        signals.append(_signal("F2", EvaluationStatus.NOT_EVALUATED, threshold=config.f2_financing_to_assets_pct))
        ratio = None
    elif financial.assets_current <= 0:
        warnings.add(WarningCode.ASSETS_NON_POSITIVE)
        signals.append(_signal("F2", EvaluationStatus.NOT_EVALUATED, threshold=config.f2_financing_to_assets_pct))
        ratio = None
    else:
        ratio = Decimal(current.amount_krw) / Decimal(financial.assets_current) * Decimal("100")
        calc = _calc(evidence, current, context.event.event_id, "F2_RATIO", "amount_over_assets", "amount_krw / assets_current * 100", ratio, [item for item in (amount_source, assets_source) if item])
        signals.append(_signal("F2", EvaluationStatus.TRIGGERED if ratio >= config.f2_financing_to_assets_pct else EvaluationStatus.NOT_TRIGGERED, value=ratio, threshold=config.f2_financing_to_assets_pct, formula="amount_krw / assets_current * 100", evidence_ids=[calc] if calc else []))

    if financial is None or financial.operating_cash_flow_current_cumulative is None or financial.operating_cash_flow_prior_cumulative is None:
        signals.append(_signal("F3", EvaluationStatus.NOT_EVALUATED))
        ocf_status = OcfStatus.NOT_EVALUATED
    else:
        both_negative = financial.operating_cash_flow_current_cumulative < 0 and financial.operating_cash_flow_prior_cumulative < 0
        calc = _calc(evidence, current, context.event.event_id, "F3_RESULT", "operating_cash_flow", "current_ocf < 0 and prior_ocf < 0", both_negative, [item for item in (_source(evidence, "F3_CURRENT"), _source(evidence, "F3_PRIOR")) if item])
        signals.append(_signal("F3", EvaluationStatus.TRIGGERED if both_negative else EvaluationStatus.NOT_TRIGGERED, value=both_negative, formula="current_ocf < 0 and prior_ocf < 0", evidence_ids=[calc] if calc else []))
        ocf_status = OcfStatus.BOTH_NEGATIVE if both_negative else OcfStatus.NOT_BOTH_NEGATIVE

    required_f4 = () if financial is None else (financial.liabilities_current, financial.equity_current, financial.liabilities_prior, financial.equity_prior)
    if financial is None or any(value is None for value in required_f4):
        signals.append(_signal("F4", EvaluationStatus.NOT_EVALUATED, threshold=config.f4_debt_ratio_increase_pp))
        debt_delta = None
    elif financial.equity_current <= 0 or financial.equity_prior <= 0:
        warnings.add(WarningCode.EQUITY_NON_POSITIVE)
        signals.append(_signal("F4", EvaluationStatus.NOT_EVALUATED, threshold=config.f4_debt_ratio_increase_pp))
        debt_delta = None
    else:
        current_ratio = Decimal(financial.liabilities_current) / Decimal(financial.equity_current) * Decimal("100")
        prior_ratio = Decimal(financial.liabilities_prior) / Decimal(financial.equity_prior) * Decimal("100")
        debt_delta = current_ratio - prior_ratio
        source_ids = {claim: _source(evidence, claim) for claim in ("F4_CURRENT_LIABILITIES", "F4_CURRENT_EQUITY", "F4_PRIOR_LIABILITIES", "F4_PRIOR_EQUITY")}
        current_calc = _calc(evidence, current, context.event.event_id, "F4_CURRENT_RATIO", "current_debt_ratio", "liabilities_current / equity_current * 100", current_ratio, [item for item in (source_ids["F4_CURRENT_LIABILITIES"], source_ids["F4_CURRENT_EQUITY"]) if item])
        prior_calc = _calc(evidence, current, context.event.event_id, "F4_PRIOR_RATIO", "prior_debt_ratio", "liabilities_prior / equity_prior * 100", prior_ratio, [item for item in (source_ids["F4_PRIOR_LIABILITIES"], source_ids["F4_PRIOR_EQUITY"]) if item])
        delta_calc = _calc(evidence, current, context.event.event_id, "F4_DELTA_PP", "debt_ratio_delta_pp", "current_ratio - prior_ratio", debt_delta, [item for item in source_ids.values() if item])
        signals.append(_signal("F4", EvaluationStatus.TRIGGERED if debt_delta >= config.f4_debt_ratio_increase_pp else EvaluationStatus.NOT_TRIGGERED, value=debt_delta, threshold=config.f4_debt_ratio_increase_pp, formula="current_ratio - prior_ratio", evidence_ids=[item for item in (current_calc, prior_calc, delta_calc) if item]))

    if context.event.correction_count == 0:
        signals.append(_signal("F5", EvaluationStatus.NOT_APPLICABLE))
    else:
        assert context.change_vector is not None
        material = [change for change in context.change_vector.changes if change.material]
        has_blocker = bool(
            context.change_vector.incomplete_comparison_fields
            or context.previous_snapshot.conflicts
            or current.conflicts
            or warnings
            & {
                WarningCode.UNMATCHED_CORRECTION,
                WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE,
                WarningCode.STRUCTURED_DOCUMENT_CONFLICT,
                WarningCode.PURPOSE_SUM_MISMATCH,
            }
        )
        status = EvaluationStatus.TRIGGERED if material else (EvaluationStatus.NOT_EVALUATED if has_blocker else EvaluationStatus.NOT_TRIGGERED)
        signals.append(_signal("F5", status, value=len(material), formula="any(material field change)", evidence_ids=[evidence_id for change in material for evidence_id in change.evidence_ids]))

    triggered = {signal.code for signal in signals if signal.evaluation_status is EvaluationStatus.TRIGGERED}
    filing, financial_codes = bool(triggered & {"F1", "F2", "F5"}), bool(triggered & {"F3", "F4"})
    priority = ReviewPriority.PRIORITY_REVIEW if filing and financial_codes else ReviewPriority.REVIEW if len(triggered) >= 2 else ReviewPriority.WATCH if triggered else ReviewPriority.INFO
    result = AnalysisResult(
        event_id=context.event.event_id, scope=context.scope, corp_code=context.event.corp_code,
        corp_name=context.corp_name, latest_submission_id=current.submission_id,
        filing_date=current.receipt_date, review_priority=priority,
        data_quality=DataQuality.COMPLETE, signals=signals, warning_codes=sorted(warnings, key=str),
        financing_amount_krw=current.amount_krw, financing_to_assets_pct=ratio,
        cb_events_365d=context.recent_event_count if context.f1_history_complete else None,
        ocf_status=ocf_status, debt_ratio_change_pp=debt_delta,
        correction_count=context.event.correction_count,
        evidence_ids=sorted({evidence_id for signal in signals for evidence_id in signal.evidence_ids}),
    )
    warnings.update(validate_evidence_coverage(result, list(evidence.records)))
    f5 = next(
        (
            signal
            for signal in result.signals
            if signal.code == "F5"
            and signal.evaluation_status is EvaluationStatus.TRIGGERED
        ),
        None,
    )
    if f5 is not None:
        assert context.change_vector is not None
        warnings.update(
            validate_f5_change_evidence_coverage(
                context.change_vector, list(evidence.records)
            )
        )
    if WarningCode.EVIDENCE_COVERAGE_MISSING in warnings:
        quality = DataQuality.FAILED
        return result.model_copy(
            update={
                "warning_codes": sorted(warnings, key=str),
                "data_quality": quality,
            }
        )
    partial = (
        any(
            signal.evaluation_status is EvaluationStatus.NOT_EVALUATED
            for signal in signals
            if signal.evaluation_status is not EvaluationStatus.NOT_APPLICABLE
        )
        or bool(warnings & _QUALITY_WARNINGS)
        or bool(
            context.change_vector
            and context.change_vector.incomplete_comparison_fields
        )
    )
    return result.model_copy(update={"warning_codes": sorted(warnings, key=str), "data_quality": DataQuality.PARTIAL if partial else DataQuality.COMPLETE})
