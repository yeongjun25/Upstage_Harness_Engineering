"""Prepare validated, source-bound Document AI cache records for Replay."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal

from .ai_cache import ValidatedJsonCache
from .disclosure_pipeline import (
    NormalizationError,
    build_disclosure_summary,
)
from .document_ai import (
    DocumentExtractor,
    extract_with_cache,
    original_reference_matches_receipt,
)
from .handoff_adapter import (
    HandoffBundle,
    HandoffStagePlan,
    _consolidated_rows,
)
from .schemas import (
    AiMode,
    DocumentExtraction,
    DocumentExtractionRequest,
    WarningCode,
)


EXTRACTION_SCHEMA_VERSION = "1.0"
DOCUMENT_ADAPTER_VERSION = "upstage-document-parse-v2"
_STABLE_FIELDS = frozenset({"bond_round", "board_decision_date"})
_MAX_EXTRACTION_ATTEMPTS = 3


class DocumentCachePreparationError(RuntimeError):
    """The declared document set cannot become a validated Replay cache."""


class DocumentCachePublicationError(DocumentCachePreparationError):
    """A validated live extraction could not be published atomically."""


def prepare_document_cache(
    bundle: HandoffBundle,
    stage_plan: HandoffStagePlan,
    cache_root: Path,
    extractor: DocumentExtractor,
    *,
    result_observer: (
        Callable[[str, Literal["live", "cache"]], None] | None
    ) = None,
) -> tuple[str, ...]:
    """Extract exactly the plan-declared document set, reusing valid cache hits."""
    if extractor.adapter_version != DOCUMENT_ADAPTER_VERSION:
        raise DocumentCachePreparationError(
            "document extractor adapter version does not match the Replay contract"
        )
    extraction_ids = document_extraction_ids(stage_plan)
    disclosure_rows = _consolidated_rows(bundle, "disclosure_page")
    disclosures = {}
    for row in disclosure_rows:
        try:
            disclosure = build_disclosure_summary(row)
        except NormalizationError as error:
            raise DocumentCachePreparationError(
                "could not normalize a declared document disclosure"
            ) from error
        if disclosure is not None:
            disclosures[disclosure.submission_id] = disclosure

    documents = {}
    for source in bundle.files:
        if source.spec.role != "document":
            continue
        if len(source.spec.submission_ids) != 1:
            raise DocumentCachePreparationError(
                "document artifact must name exactly one submission"
            )
        submission_id = source.spec.submission_ids[0]
        if source.relative_path != f"documents/{submission_id}.zip":
            raise DocumentCachePreparationError(
                "document artifact path does not match its submission"
            )
        if submission_id in documents:
            raise DocumentCachePreparationError(
                f"duplicate document artifact: {submission_id}"
            )
        documents[submission_id] = source

    linked_originals = {
        correction_id: link.original_submission_id
        for link in stage_plan.correction_links
        for correction_id in link.correction_submission_ids
    }
    cache = ValidatedJsonCache(cache_root)
    for submission_id in extraction_ids:
        disclosure = disclosures.get(submission_id)
        if disclosure is None:
            raise DocumentCachePreparationError(
                f"declared document disclosure is unavailable: {submission_id}"
            )
        source = documents.get(submission_id)
        if source is None:
            raise DocumentCachePreparationError(
                f"declared document artifact is unavailable: {submission_id}"
            )
        request = DocumentExtractionRequest(
            case_id=stage_plan.case_id,
            mode=AiMode.PREFER_LIVE,
            submission_id=submission_id,
            document_bytes=source.data,
            call_required=True,
        )
        original_id = linked_originals.get(submission_id)

        def require_plan_fields(extraction: DocumentExtraction) -> None:
            if submission_id in stage_plan.document_backed_submission_ids:
                fields = {item.field for item in extraction.snapshot_fields}
                if not _STABLE_FIELDS.issubset(fields):
                    raise DocumentCachePreparationError(
                        f"document extraction lacks stable keys: {submission_id}"
                    )
            if original_id is None:
                return
            original = disclosures.get(original_id)
            if original is None:
                raise DocumentCachePreparationError(
                    f"linked original disclosure is unavailable: {original_id}"
                )
            reference = extraction.original_reference
            if (
                reference is None
                or not original_reference_matches_receipt(
                    reference.first_submission_date,
                    original.receipt_date,
                )
            ):
                raise DocumentCachePreparationError(
                    f"document original reference contradicts link: {submission_id}"
                )

        last_error: DocumentCachePreparationError | None = None
        for _ in range(_MAX_EXTRACTION_ATTEMPTS):
            try:
                result = extract_with_cache(
                    request,
                    extractor,
                    cache,
                    extraction_schema_version=EXTRACTION_SCHEMA_VERSION,
                    extraction_validator=require_plan_fields,
                )
                if WarningCode.AI_CACHE_INVALID in result.warning_codes:
                    raise DocumentCachePublicationError(
                        f"document cache publication failed: {submission_id}"
                    )
                extraction = result.extraction
                if extraction is None:
                    raise DocumentCachePreparationError(
                        f"document extraction is unavailable: {submission_id}"
                    )
                break
            except DocumentCachePublicationError:
                raise
            except DocumentCachePreparationError as error:
                last_error = error
        else:
            assert last_error is not None
            raise last_error
        if result.source not in {"live", "cache"}:
            raise DocumentCachePreparationError(
                f"document cache source is invalid: {submission_id}"
            )
        if result_observer is not None:
            result_observer(submission_id, result.source)
    return extraction_ids


def document_extraction_ids(
    stage_plan: HandoffStagePlan,
) -> tuple[str, ...]:
    ordered: dict[str, None] = {
        submission_id: None
        for submission_id in stage_plan.document_backed_submission_ids
    }
    for link in stage_plan.correction_links:
        for submission_id in link.correction_submission_ids:
            ordered.setdefault(submission_id, None)
    return tuple(ordered)
