from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import uuid
from contextlib import contextmanager
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import ValidationError

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.config import load_settings_bytes, load_watchlist_bytes
from signaldart.document_ai import (
    extract_with_cache as extract_document_with_cache,
    original_reference_matches_receipt,
)
from signaldart.event_registry import (
    match_linked_correction,
    match_or_create_event,
)
from signaldart.evidence import EvidenceBuilder, build_source_evidence_builder
from signaldart.financial_pipeline import (
    build_financial_snapshot,
    load_account_mapping,
    select_latest_financial_report,
)
from signaldart.output_contracts import (
    OutputManifest,
    portfolio_submission_anchor_sha256,
    validate_safe_run_id,
)
from signaldart.portfolio_analysis import (
    PortfolioAggregationContext,
    aggregate_portfolio_findings,
)
from signaldart.schemas import (
    AiMode,
    AnalysisContext,
    AnalysisResult,
    AnalysisScope,
    AppSettings,
    CBEvent,
    CBSubmissionSnapshot,
    ConflictCandidate,
    CorrectionChangeVector,
    DataQuality,
    DisclosureSummary,
    DocumentExtractionResult,
    DocumentExtractionRequest,
    EvidenceDraft,
    EvidenceRecord,
    EvaluationStatus,
    EventRegistry,
    FinancialReportCandidate,
    NarrativeResult,
    PortfolioSubmissionAnchor,
    ReplayBundle,
    ReplayRunRequest,
    ReplayState,
    ReportingBundle,
    ReviewPriority,
    RunContext,
    RunFailure,
    RunLog,
    RunStatus,
    RunnerDependencies,
    SignalEvaluation,
    SolarRequest,
    SolarSignal,
    SourceLocation,
    StructuredDocumentConflict,
    WarningCode,
    WatchlistEntry,
)
from signaldart.signal_engine import build_change_vector, evaluate_signals
from signaldart.solar import generate_with_cache as generate_solar_with_cache


_CASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}
_RUN_ID_LOCK = threading.Lock()
_ISSUED_RUN_IDS: dict[str, int] = {}
_FALLBACK_RUN_LOCKS_GUARD = threading.Lock()
_FALLBACK_RUN_LOCKS: dict[tuple[int, str], threading.Lock] = {}


class RunnerError(RuntimeError):
    """Base error for Replay orchestration."""


class RunnerValidationError(RunnerError):
    """A request or injected runtime dependency violates the Replay contract."""


class StateDriftError(RunnerValidationError):
    """Committed state belongs to different configuration or fixture inputs."""


class StageOrderError(RunnerValidationError):
    """A request would expose state from a later Replay stage."""


class RunnerExecutionError(RunnerError):
    """A non-isolated execution failure aborted the run."""


class _DocumentBackedInputError(RunnerExecutionError):
    """A declared sparse input could not be source-backed before matching."""


@dataclass(frozen=True, slots=True)
class _EventAnalysis:
    event: CBEvent
    result: AnalysisResult
    evidence: tuple[Any, ...]
    vector: CorrectionChangeVector | None


@dataclass(frozen=True, slots=True)
class _SubmissionOutcome:
    registry: EventRegistry
    processed: bool
    event_processed: bool
    event_id: str | None = None
    warning_codes: tuple[WarningCode, ...] = ()
    document_ai_fallback_count: int = 0


@dataclass(frozen=True, slots=True)
class _Failure:
    submission_id: str
    corp_code: str
    pipeline_step: Literal[
        "submission_processing",
        "dependency_resolution",
        "final_analysis",
    ]
    error: Exception


@dataclass(frozen=True, slots=True)
class _PreparedReplayRuntime:
    config_bytes: bytes
    settings: AppSettings
    project_root: Path
    watchlist_path: Path
    watchlist_bytes: bytes
    watchlist: tuple[WatchlistEntry, ...]
    cases_root: Path
    output_root: Path
    cache_root: Path


class _DeterministicFallbackGenerator:
    adapter_version = "harness-solar-pro3-v1"
    # FAKE mode deliberately refuses network-capable generators before calling.
    network_capable = True

    def generate(self, request: SolarRequest) -> Any:  # pragma: no cover
        raise AssertionError("deterministic fallback generator must never be called")


def run_replay(
    request: ReplayRunRequest,
    dependencies: RunnerDependencies,
    *,
    run_id_factory: Callable[[datetime], str] | Callable[[], str] | None = None,
) -> RunLog:
    """Run one validated, Replay-only invocation and commit state after output."""

    request = _revalidate_request(request)
    _validate_case_id(request.case_id)
    if not request.stage.strip():
        raise RunnerValidationError("stage must be non-blank")

    prepared = _prepare_replay_runtime(request, dependencies)
    with _exclusive_case_run(dependencies.state_store, request.case_id):
        return _run_replay_locked(
            request,
            dependencies,
            prepared=prepared,
            run_id_factory=run_id_factory,
        )


def _run_replay_locked(
    request: ReplayRunRequest,
    dependencies: RunnerDependencies,
    *,
    prepared: _PreparedReplayRuntime,
    run_id_factory: Callable[[datetime], str] | Callable[[], str] | None,
) -> RunLog:
    config_bytes = prepared.config_bytes
    settings = prepared.settings
    project_root = prepared.project_root
    watchlist_path = prepared.watchlist_path
    watchlist_bytes = prepared.watchlist_bytes
    watchlist = prepared.watchlist
    cases_root = prepared.cases_root

    # The loader validates case/stage/manifest/checksums and retains immutable
    # runtime bytes. It must complete before an explicitly requested reset.
    bundle = _load_bundle(
        dependencies.replay_loader,
        cases_root,
        request.case_id,
        request.stage,
    )
    _validate_manifest_watchlist_binding(
        bundle.manifest.watchlist_path,
        watchlist_path,
        project_root,
    )
    _validate_scope_membership(bundle, watchlist)
    config_hash = _configuration_input_hash(config_bytes, watchlist_bytes)
    manifest_hash = _model_hash(bundle.manifest.model_dump(mode="json"))
    query_start, query_end = _replay_query_bounds(
        bundle.stage.as_of_datetime.date(),
        settings.monitoring.recent_event_lookback_days,
    )
    _validate_runtime_cache_destinations(
        bundle,
        prepared.cache_root,
    )

    state_store = dependencies.state_store
    if request.reset_state:
        if not settings.replay.allow_state_reset:
            raise RunnerValidationError("Replay state reset is disabled by configuration")
        state_store.reset(request.case_id)
    committed_state, committed_registry = state_store.load(request.case_id)
    committed_registry = _clone_registry(committed_registry)
    _validate_state_compatibility(
        committed_state,
        bundle,
        config_hash=config_hash,
        manifest_hash=manifest_hash,
    )

    started_at = _clock_now(dependencies.clock)
    output_root = prepared.output_root
    run_id = _issue_run_id(
        started_at,
        output_root,
        factory=run_id_factory,
        clock=dependencies.clock,
    )

    cache_root = prepared.cache_root
    _seed_runtime_cache(bundle, cache_root)
    cache = ValidatedJsonCache(cache_root)
    account_mapping = load_account_mapping(
        Path(__file__).resolve().parents[2] / "references" / "account-mapping.yaml"
    )

    visible_ids = tuple(bundle.stage.visible_submission_ids)
    processed_before = set(committed_state.processed_submission_ids)
    new_ids = [
        submission_id
        for submission_id in visible_ids
        if submission_id not in processed_before
    ]
    disclosure_by_id = {
        disclosure.submission_id: disclosure for disclosure in bundle.disclosures
    }
    snapshot_by_id = {
        snapshot.submission_id: snapshot for snapshot in bundle.cb_records
    }
    ordered_new_ids = sorted(
        new_ids,
        key=lambda submission_id: (
            disclosure_by_id[submission_id].receipt_date,
            submission_id,
        ),
    )

    working_registry = _clone_registry(committed_registry)
    successful_ids: set[str] = set()
    failures: list[_Failure] = []
    run_warnings: list[WarningCode] = []
    partial_corps: set[str] = set()
    event_processed_ids: set[str] = set()
    new_submission_ids_by_event: dict[str, set[str]] = {}
    failed_predecessors: list[
        tuple[DisclosureSummary, CBSubmissionSnapshot]
    ] = []
    document_fallback_count = 0

    for submission_id in ordered_new_ids:
        disclosure = disclosure_by_id[submission_id]
        snapshot = snapshot_by_id[submission_id]
        if _should_defer_correction(
            disclosure,
            snapshot,
            working_registry,
            failed_predecessors,
            bundle=bundle,
        ):
            failures.append(
                _Failure(
                    submission_id=submission_id,
                    corp_code=disclosure.corp_code,
                    pipeline_step="dependency_resolution",
                    error=_DocumentBackedInputError(
                        "submission deferred after a same-event predecessor failed"
                    ),
                )
            )
            failed_predecessors.append((disclosure, snapshot))
            run_warnings.append(
                WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE
            )
            document_fallback_count += 1
            partial_corps.add(disclosure.corp_code)
            continue
        try:
            outcome = _process_new_submission(
                disclosure=disclosure,
                snapshot=snapshot,
                registry=working_registry,
                bundle=bundle,
                settings=settings,
                dependencies=dependencies,
                cache=cache,
                run_id=run_id,
                watchlist=watchlist,
                account_mapping=account_mapping,
            )
        except Exception as exc:
            if not settings.execution.continue_on_company_error:
                detail = str(exc) or exc.__class__.__name__
                raise RunnerExecutionError(detail) from exc
            failures.append(
                _Failure(
                    submission_id=submission_id,
                    corp_code=disclosure.corp_code,
                    pipeline_step="submission_processing",
                    error=exc,
                )
            )
            if isinstance(exc, _DocumentBackedInputError):
                run_warnings.append(
                    WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE
                )
                document_fallback_count += 1
                partial_corps.add(disclosure.corp_code)
            failed_predecessors.append((disclosure, snapshot))
            continue
        working_registry = outcome.registry
        if outcome.processed:
            successful_ids.add(submission_id)
        if outcome.event_processed:
            assert outcome.event_id is not None
            event_processed_ids.add(outcome.event_id)
            new_submission_ids_by_event.setdefault(
                outcome.event_id,
                set(),
            ).add(submission_id)
        document_fallback_count += outcome.document_ai_fallback_count
        run_warnings.extend(outcome.warning_codes)
        if WarningCode.UNMATCHED_CORRECTION in outcome.warning_codes:
            partial_corps.add(disclosure.corp_code)

    analyses: list[_EventAnalysis]
    final_analysis_failures: list[_Failure] = []
    terminal_failed_events: list[
        tuple[CBEvent, DisclosureSummary | None, _Failure]
    ] = []
    while True:
        candidate_analyses: list[_EventAnalysis] = []
        terminal_failures: list[
            tuple[CBEvent, DisclosureSummary | None, _Failure]
        ] = []
        rollback_failures: list[_Failure] = []
        rollback_event_ids: set[str] = set()
        for event in sorted(working_registry.events, key=lambda item: item.event_id):
            filing_date = event.latest_snapshot.receipt_date
            if not query_start <= filing_date <= query_end:
                continue
            disclosure = disclosure_by_id.get(event.latest_submission_id)
            try:
                if disclosure is None:
                    raise RunnerExecutionError(
                        "committed event is absent from stage-visible disclosures"
                    )
                candidate_analyses.append(
                    _analyse_event(
                        event=event,
                        disclosure=disclosure,
                        registry=working_registry,
                        bundle=bundle,
                        settings=settings,
                        run_id=run_id,
                        watchlist=watchlist,
                        account_mapping=account_mapping,
                    )
                )
            except Exception as exc:
                if not settings.execution.continue_on_company_error:
                    detail = str(exc) or exc.__class__.__name__
                    raise RunnerExecutionError(detail) from exc
                new_event_submissions = new_submission_ids_by_event.get(
                    event.event_id,
                    set(),
                )
                failed_submission_id = (
                    sorted(new_event_submissions)[-1]
                    if new_event_submissions
                    else event.latest_submission_id
                )
                failure = _Failure(
                    submission_id=failed_submission_id,
                    corp_code=event.corp_code,
                    pipeline_step="final_analysis",
                    error=exc,
                )
                if new_event_submissions:
                    rollback_event_ids.add(event.event_id)
                    rollback_failures.append(failure)
                else:
                    terminal_failures.append(
                        (event, disclosure, failure)
                    )

        if not rollback_event_ids:
            analyses = candidate_analyses
            terminal_failed_events = terminal_failures
            final_analysis_failures.extend(
                failure
                for _, _, failure in terminal_failures
            )
            break

        final_analysis_failures.extend(rollback_failures)
        for event_id in rollback_event_ids:
            rolled_back_ids = new_submission_ids_by_event.pop(event_id)
            successful_ids.difference_update(rolled_back_ids)
            event_processed_ids.discard(event_id)
        working_registry = _rollback_registry_events(
            working_registry,
            committed_registry,
            rollback_event_ids,
        )

    failures.extend(final_analysis_failures)
    if failures and not analyses and not all(
        isinstance(failure.error, _DocumentBackedInputError)
        for failure in failures
    ):
        raise RunnerExecutionError(
            "all Replay event analyses failed; state was not advanced"
        )
    analyses.extend(
        _failed_event_analysis(
            event=event,
            disclosure=disclosure,
            failure=failure,
            run_id=run_id,
            scope=bundle.scope,
            stage=bundle.stage.name,
            watchlist=watchlist,
        )
        for event, disclosure, failure in terminal_failed_events
    )

    results = [analysis.result for analysis in analyses]
    evidence = _merge_analysis_evidence(analyses)
    vectors = [
        analysis.vector
        for analysis in analyses
        if analysis.vector is not None
    ]
    analyzed_events = [analysis.event for analysis in analyses]

    scope_corp_codes = (
        {entry.corp_code for entry in watchlist}
        if bundle.scope is AnalysisScope.WATCHLIST
        else {item.corp_code for item in bundle.disclosures}
    )
    scope_company_count = len(scope_corp_codes)
    selected_event_submission_ids = {
        submission_id
        for event in analyzed_events
        for submission_id in event.submission_ids
    }
    scoped_disclosures = tuple(
        disclosure
        for disclosure in bundle.disclosures
        if (
            disclosure.submission_id in selected_event_submission_ids
            or query_start <= disclosure.receipt_date <= query_end
        )
    )
    event_id_by_submission = {
        submission_id: event.event_id
        for event in analyzed_events
        for submission_id in event.submission_ids
    }
    submission_anchors = [
        PortfolioSubmissionAnchor(
            scope=bundle.scope,
            disclosure=disclosure,
            event_id=event_id_by_submission.get(disclosure.submission_id),
            is_new=disclosure.submission_id in new_ids,
        )
        for disclosure in scoped_disclosures
    ]
    submission_evidence = _build_portfolio_submission_evidence(
        scoped_disclosures,
        analyzed_events,
        run_id=run_id,
        stage=bundle.stage.name,
    )
    existing_evidence_ids = {
        record.evidence_id for record in evidence
    }
    if existing_evidence_ids.intersection(
        record.evidence_id for record in submission_evidence
    ):
        raise RunnerExecutionError(
            "portfolio submission evidence ID collision"
        )
    evidence.extend(submission_evidence)
    portfolio = aggregate_portfolio_findings(
        analyzed_events,
        results,
        vectors,
        PortfolioAggregationContext(
            run_id=run_id,
            scope=bundle.scope,
            company_count=scope_company_count,
            query_start_date=query_start,
            query_end_date=query_end,
            submissions=scoped_disclosures,
            submission_evidence=submission_evidence,
            company_corp_codes=tuple(sorted(scope_corp_codes)),
            stage=bundle.stage.name,
        ),
    )

    narratives: list[NarrativeResult] = []
    for analysis in analyses:
        solar_request = _build_solar_request(analysis)
        if not _has_grounded_narrative_input(solar_request):
            continue
        try:
            narrative = generate_solar_with_cache(
                solar_request,
                dependencies.narrative_generator,
                cache,
                case_id=bundle.case_id,
                mode=AiMode(settings.solar.mode),
                prompt_version=settings.solar.prompt_version,
            )
        except Exception:
            narrative = generate_solar_with_cache(
                solar_request,
                _DeterministicFallbackGenerator(),
                cache,
                case_id=bundle.case_id,
                mode=AiMode.FAKE,
                prompt_version=settings.solar.prompt_version,
            )
        if not narrative.response.evidence_ids:
            continue
        narratives.append(narrative)
        run_warnings.extend(narrative.warning_codes)

    run_warnings.extend(
        warning
        for result in results
        for warning in result.warning_codes
    )
    unique_warnings = sorted(set(run_warnings), key=str)
    run_failures = sorted(
        (
            RunFailure(
                corp_code=failure.corp_code,
                submission_id=failure.submission_id,
                pipeline_step=failure.pipeline_step,
                error_code=_failure_error_code(failure.error),
            )
            for failure in failures
        ),
        key=lambda failure: (
            failure.corp_code,
            failure.submission_id,
            failure.pipeline_step,
            failure.error_code,
        ),
    )
    company_counts = _company_counts(
        results,
        failures,
        partial_corps=partial_corps,
        company_universe=scope_corp_codes,
    )
    run_status = (
        RunStatus.PARTIAL_SUCCESS
        if failures
        or company_counts[1]
        or company_counts[2]
        else RunStatus.SUCCESS
    )
    finished_at = _clock_now(dependencies.clock)
    if finished_at < started_at:
        raise RunnerValidationError("clock moved backwards during Replay run")
    final_output_path = (output_root.resolve() / run_id).resolve()
    run_log = RunLog(
        run_id=run_id,
        mode="replay",
        case_id=bundle.case_id,
        stage=bundle.stage.name,
        started_at=started_at,
        finished_at=finished_at,
        run_status=run_status,
        watchlist_count=len(watchlist),
        new_submissions_found=len(new_ids),
        events_processed=len(event_processed_ids),
        duplicate_submissions_skipped=len(visible_ids) - len(new_ids),
        companies_succeeded=company_counts[0],
        companies_partial=company_counts[1],
        companies_failed=company_counts[2],
        document_ai_fallback_count=document_fallback_count,
        llm_fallback_count=sum(
            narrative.llm_fallback_count_increment for narrative in narratives
        ),
        portfolio_metrics_generated=True,
        analysis_findings_generated=True,
        warnings=unique_warnings,
        failures=run_failures,
        output_path=str(final_output_path),
    )
    reporting_bundle = ReportingBundle(
        run_context=RunContext(
            run_id=run_id,
            as_of_datetime=bundle.stage.as_of_datetime,
            case_id=bundle.case_id,
            stage=bundle.stage.name,
            scope=bundle.scope,
            watchlist_count=len(watchlist),
            new_submissions_found=len(new_ids),
            new_submission_ids=sorted(new_ids),
            submission_anchor_sha256_by_id={
                anchor.disclosure.submission_id:
                portfolio_submission_anchor_sha256(anchor)
                for anchor in submission_anchors
            },
        ),
        submissions=submission_anchors,
        results=results,
        portfolio_analyses=[portfolio],
        evidence=evidence,
        narratives=narratives,
        run_log=run_log,
    )

    output_manifest = _publish_outputs(
        dependencies.reporter,
        reporting_bundle,
        output_root,
    )
    if Path(output_manifest.root).resolve() != final_output_path:
        raise RunnerExecutionError(
            "reporter promoted outputs to an unexpected run directory"
        )

    next_state = ReplayState(
        case_id=bundle.case_id,
        last_completed_stage=bundle.stage.name,
        last_successful_run_at=finished_at,
        processed_submission_ids=sorted(
            processed_before | successful_ids
        ),
        config_hash=config_hash,
        manifest_hash=manifest_hash,
        last_run_id=run_id,
    )
    state_store.commit(
        bundle.case_id,
        next_state,
        working_registry,
        expected_state=committed_state,
    )
    return run_log.model_copy(update={"output_path": output_manifest.root})


def _merge_analysis_evidence(
    analyses: Sequence[_EventAnalysis],
) -> list[EvidenceRecord]:
    ordered: list[EvidenceRecord] = []
    payload_by_id: dict[str, dict[str, Any]] = {}
    for analysis in analyses:
        for candidate in analysis.evidence:
            try:
                record = EvidenceRecord.model_validate(
                    candidate.model_dump(mode="python")
                )
            except (AttributeError, TypeError, ValueError, ValidationError) as exc:
                raise RunnerExecutionError(
                    "analysis produced an invalid evidence record"
                ) from exc
            payload = record.model_dump(mode="json")
            existing = payload_by_id.get(record.evidence_id)
            if existing is None:
                payload_by_id[record.evidence_id] = payload
                ordered.append(record)
            elif existing != payload:
                raise RunnerExecutionError(
                    f"evidence ID collision: {record.evidence_id}"
                )
    return ordered


def _build_portfolio_submission_evidence(
    disclosures: Sequence[DisclosureSummary],
    events: Sequence[CBEvent],
    *,
    run_id: str,
    stage: str,
) -> tuple[EvidenceRecord, ...]:
    event_id_by_submission = {
        submission_id: event.event_id
        for event in events
        for submission_id in event.submission_ids
    }
    builder = EvidenceBuilder(run_id, replay_stage=stage)
    for disclosure in sorted(
        disclosures,
        key=lambda item: (
            item.receipt_date,
            item.submission_id,
        ),
    ):
        builder.add_source(
            EvidenceDraft(
                run_id=run_id,
                corp_code=disclosure.corp_code,
                event_id=event_id_by_submission.get(
                    disclosure.submission_id
                ),
                submission_id=disclosure.submission_id,
                claim_code=(
                    "PORTFOLIO_CORRECTION_SUBMISSION"
                    if disclosure.is_correction
                    else "PORTFOLIO_SUBMISSION"
                ),
                source_type="disclosure_registry",
                source_submission_id=disclosure.submission_id,
                field_or_account="submission_id",
                normalized_value=disclosure.submission_id,
            )
        )
    return builder.records


@contextmanager
def _exclusive_case_run(state_store: Any, case_id: str) -> Any:
    run_lock = getattr(state_store, "run_lock", None)
    if callable(run_lock):
        with run_lock(case_id):
            yield
        return

    key = (id(state_store), case_id)
    with _FALLBACK_RUN_LOCKS_GUARD:
        lock = _FALLBACK_RUN_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


def _revalidate_request(request: ReplayRunRequest) -> ReplayRunRequest:
    if not isinstance(request, ReplayRunRequest):
        raise RunnerValidationError("request must be a ReplayRunRequest")
    try:
        return ReplayRunRequest.model_validate(request.model_dump(mode="python"))
    except (ValidationError, TypeError, ValueError) as exc:
        raise RunnerValidationError(f"invalid Replay request: {exc}") from exc


def _validate_case_id(case_id: str) -> None:
    if (
        not _CASE_ID_PATTERN.fullmatch(case_id)
        or case_id.endswith((".", " "))
        or case_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        raise RunnerValidationError(
            "case_id must be one safe cross-platform path segment"
        )


def _read_input_bytes(path: Path, *, label: str) -> bytes:
    """Read one validated input from the same descriptor whose identity is checked."""

    flags = os.O_RDONLY
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise RunnerValidationError(f"could not open {label}") from exc
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise RunnerValidationError(
                f"{label} path must be one regular, non-hard-linked file"
            )
        try:
            current = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise RunnerValidationError(
                f"could not inspect {label} path"
            ) from exc
        if (
            stat.S_ISLNK(current.st_mode)
            or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
        ):
            raise RunnerValidationError(
                f"{label} path changed while opening or is a symlink"
            )
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise RunnerValidationError(f"could not read {label}") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _configuration_root(config_path: Path) -> Path:
    resolved = config_path.resolve()
    return resolved.parent.parent if resolved.parent.name == "config" else resolved.parent


def _replay_query_bounds(
    query_end: date,
    lookback_days: int,
) -> tuple[date, date]:
    bounded_days = max(1, lookback_days)
    try:
        query_start = query_end - timedelta(days=bounded_days - 1)
    except (OverflowError, ValueError) as exc:
        raise RunnerValidationError(
            "monitoring.recent_event_lookback_days exceeds "
            "the supported date range"
        ) from exc
    return query_start, query_end


def _configured_path(raw: str, project_root: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else project_root / path


def _absolute_unresolved(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _is_link_like(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(
        callable(is_junction) and is_junction()
    )


def _validate_real_directory_path(path: Path, *, label: str) -> None:
    current = path
    while True:
        try:
            exists = os.path.lexists(current)
            if exists and (
                _is_link_like(current)
                or not current.is_dir()
            ):
                raise RunnerValidationError(
                    f"writable {label} root must be a real directory path"
                )
        except OSError as exc:
            raise RunnerValidationError(
                f"could not validate writable {label} root"
            ) from exc
        parent = current.parent
        if parent == current:
            break
        current = parent


def _prepare_replay_runtime(
    request: ReplayRunRequest,
    dependencies: RunnerDependencies,
) -> _PreparedReplayRuntime:
    config_path = Path(request.config_path)
    config_bytes = (
        dependencies.config_snapshot
        if dependencies.config_snapshot is not None
        else _read_input_bytes(config_path, label="config")
    )
    settings = load_settings_bytes(config_bytes)
    project_root = _configuration_root(config_path)
    cases_root = _configured_path(
        settings.replay.cases_root,
        project_root,
    ).resolve()
    configured_state_root = _configured_path(
        settings.replay.state_root,
        project_root,
    )
    output_root = _configured_path(settings.outputs.root_dir, project_root)
    configured_state_root = _absolute_unresolved(configured_state_root)
    output_root = _absolute_unresolved(output_root)
    cache_root = _absolute_unresolved(
        configured_state_root.parent / "cache"
    )
    _validate_writable_roots(
        cases_root=cases_root,
        configured_state_root=configured_state_root,
        output_root=output_root,
        cache_root=cache_root,
        state_store=dependencies.state_store,
    )
    watchlist_path = _configured_path(
        settings.monitoring.watchlist_path,
        project_root,
    )
    watchlist_bytes = _read_input_bytes(watchlist_path, label="watchlist")
    watchlist = tuple(
        load_watchlist_bytes(
            watchlist_bytes,
            settings.monitoring.required_active_company_count,
        )
    )
    return _PreparedReplayRuntime(
        config_bytes=config_bytes,
        settings=settings,
        project_root=project_root,
        watchlist_path=watchlist_path,
        watchlist_bytes=watchlist_bytes,
        watchlist=watchlist,
        cases_root=cases_root,
        output_root=output_root,
        cache_root=cache_root,
    )


def _validate_writable_roots(
    *,
    cases_root: Path,
    configured_state_root: Path,
    output_root: Path,
    cache_root: Path,
    state_store: Any,
) -> None:
    fixture_root = cases_root.resolve()
    actual_state_value = getattr(state_store, "root", None)
    actual_state_root = (
        _absolute_unresolved(actual_state_value)
        if actual_state_value is not None
        else None
    )
    configured_state_root = _absolute_unresolved(configured_state_root)
    output_root = _absolute_unresolved(output_root)
    cache_root = _absolute_unresolved(cache_root)
    writable_roots = [
        ("replay state", configured_state_root),
        ("output", output_root),
        ("runtime cache", cache_root),
    ]
    if (
        actual_state_root is not None
        and actual_state_root != configured_state_root
    ):
        writable_roots.append(("injected state store", actual_state_root))

    for label, writable_root in writable_roots:
        _validate_real_directory_path(writable_root, label=label)
        comparable_root = writable_root.resolve()
        if _is_relative_to(comparable_root, fixture_root) or _is_relative_to(
            fixture_root,
            comparable_root,
        ):
            raise RunnerValidationError(
                f"writable {label} root must be separate from Replay fixtures"
            )

    if (
        actual_state_root is not None
        and actual_state_root != configured_state_root
    ):
        raise RunnerValidationError(
            "injected state store root does not match replay.state_root"
        )


def _validate_manifest_watchlist_binding(
    declared_path: str,
    configured_path: Path,
    project_root: Path,
) -> None:
    raw_parts = declared_path.split("/")
    if (
        not declared_path
        or "\x00" in declared_path
        or "\\" in declared_path
        or declared_path.startswith("/")
        or re.match(r"^[A-Za-z]:", declared_path)
        or any(part in {"", ".", ".."} for part in raw_parts)
    ):
        raise RunnerValidationError(
            "manifest watchlist_path must be a safe relative POSIX path"
        )
    relative = PurePosixPath(declared_path)
    if relative.is_absolute() or relative.as_posix() != declared_path:
        raise RunnerValidationError(
            "manifest watchlist_path must be canonical and relative"
        )
    declared = project_root.joinpath(*relative.parts).resolve()
    configured = configured_path.resolve()
    if declared != configured:
        raise RunnerValidationError(
            "configured watchlist does not match manifest watchlist_path"
        )


def _configuration_input_hash(config_bytes: bytes, watchlist_bytes: bytes) -> str:
    digest = hashlib.sha256()
    digest.update(b"SignalDART Replay configuration inputs v1\x00")
    for label, payload in (
        (b"config.yaml", config_bytes),
        (b"watchlist.csv", watchlist_bytes),
    ):
        digest.update(len(label).to_bytes(2, "big"))
        digest.update(label)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _validate_scope_membership(
    bundle: ReplayBundle,
    watchlist: Sequence[WatchlistEntry],
) -> None:
    if bundle.scope is not AnalysisScope.WATCHLIST:
        return
    allowed = {entry.corp_code for entry in watchlist}
    observed = {
        *(item.corp_code for item in bundle.disclosures),
        *(item.corp_code for item in bundle.cb_records),
        *(item.corp_code for item in bundle.financial_candidates),
        *(item.corp_code for item in bundle.history_events),
    }
    outside = sorted(observed - allowed)
    if outside:
        raise RunnerValidationError(
            "watchlist Replay case contains companies outside the configured "
            "active watchlist: "
            + ", ".join(outside)
        )


def _load_bundle(
    loader: Any,
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    if callable(loader):
        loaded = loader(cases_root, case_id, stage)
    elif callable(getattr(loader, "load_replay_case", None)):
        loaded = loader.load_replay_case(cases_root, case_id, stage)
    else:
        raise RunnerValidationError("replay_loader is not callable")
    if not isinstance(loaded, ReplayBundle):
        raise RunnerValidationError("replay_loader did not return a ReplayBundle")
    try:
        return ReplayBundle.model_validate(loaded.model_dump(mode="python"))
    except (ValidationError, TypeError, ValueError) as exc:
        raise RunnerValidationError(f"invalid Replay bundle: {exc}") from exc


def _validate_state_compatibility(
    state: ReplayState,
    bundle: ReplayBundle,
    *,
    config_hash: str,
    manifest_hash: str,
) -> None:
    if state.last_completed_stage is None:
        return
    if state.config_hash != config_hash:
        raise StateDriftError("committed state config hash does not match")
    if state.manifest_hash != manifest_hash:
        raise StateDriftError("committed state manifest hash does not match")
    stage_names = [stage.name for stage in bundle.manifest.stages]
    if state.last_completed_stage not in stage_names:
        raise StateDriftError("committed state stage is absent from the manifest")
    requested_index = stage_names.index(bundle.stage.name)
    committed_index = stage_names.index(state.last_completed_stage)
    if requested_index < committed_index:
        raise StageOrderError(
            "non-monotonic Replay stage requires an explicit validated reset"
        )


def _clock_now(clock: Any) -> datetime:
    if callable(clock):
        value = clock()
    elif callable(getattr(clock, "now", None)):
        value = clock.now()
    else:
        raise RunnerValidationError("clock must be callable or expose now()")
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise RunnerValidationError("clock must return a timezone-aware datetime")
    return value


def _issue_run_id(
    now: datetime,
    output_root: Path,
    *,
    factory: Callable[[datetime], str] | Callable[[], str] | None,
    clock: Any,
) -> str:
    selected_factory = factory
    if selected_factory is None and callable(getattr(clock, "new_run_id", None)):
        selected_factory = clock.new_run_id
    if selected_factory is None:
        base = (
            f"run-{now.astimezone().strftime('%Y%m%dT%H%M%S%f%z')}-"
            f"{uuid.uuid4().hex[:12]}"
        )
    else:
        try:
            base = selected_factory(now)
        except TypeError:
            base = selected_factory()
    validate_safe_run_id(base)
    with _RUN_ID_LOCK:
        sequence = _ISSUED_RUN_IDS.get(base, 0)
        while True:
            sequence += 1
            candidate = base if sequence == 1 else f"{base}-{sequence}"
            validate_safe_run_id(candidate)
            if not (output_root / candidate).exists():
                _ISSUED_RUN_IDS[base] = sequence
                return candidate


def _seed_runtime_cache(bundle: ReplayBundle, cache_root: Path) -> None:
    _validate_runtime_cache_destinations(bundle, cache_root)
    for artifact, destination in _cache_seed_destinations(
        bundle,
        cache_root,
    ):
        data = bundle.artifact_bytes(artifact.relative_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink() or (
            destination.exists() and not destination.is_file()
        ):
            raise RunnerValidationError(
                "writable cache seed destination is not a regular file"
            )
        try:
            descriptor = os.open(
                destination,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            continue
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            destination.unlink(missing_ok=True)
            raise


def _cache_seed_destinations(
    bundle: ReplayBundle,
    cache_root: Path,
) -> tuple[tuple[Any, Path], ...]:
    ai_cache_root = _runtime_ai_cache_root(bundle, cache_root)
    cache = ValidatedJsonCache(cache_root)
    destinations: list[tuple[Any, Path]] = []
    for artifact in bundle.runtime_artifacts:
        if artifact.role != "preseeded_ai_cache":
            continue
        relative = PurePosixPath(artifact.relative_path)
        try:
            destination = _absolute_unresolved(
                cache.cache_path(
                    bundle.case_id,
                    str(artifact.namespace),
                    relative.stem,
                )
            )
        except ValueError as exc:
            raise RunnerValidationError(
                "preseeded cache path is invalid"
            ) from exc
        if not _is_relative_to(destination, ai_cache_root):
            raise RunnerValidationError(
                "preseeded cache path escaped its case"
            )
        destinations.append((artifact, destination))
    return tuple(destinations)


def _runtime_ai_cache_root(
    bundle: ReplayBundle,
    cache_root: Path,
) -> Path:
    return _absolute_unresolved(
        cache_root / "replay" / "cases"
    )


def _validate_runtime_cache_destinations(
    bundle: ReplayBundle,
    cache_root: Path,
) -> None:
    _validate_real_directory_path(
        _runtime_ai_cache_root(bundle, cache_root),
        label="runtime cache",
    )
    for _, destination in _cache_seed_destinations(
        bundle,
        cache_root,
    ):
        _validate_real_directory_path(
            destination.parent,
            label="runtime cache",
        )
        try:
            destination_exists = os.path.lexists(destination)
            invalid_destination = destination_exists and (
                _is_link_like(destination)
                or not destination.is_file()
            )
        except OSError as exc:
            raise RunnerValidationError(
                "could not validate writable runtime cache seed"
            ) from exc
        if invalid_destination:
            raise RunnerValidationError(
                "writable runtime cache seed must be a regular file"
            )


def _process_new_submission(
    *,
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    registry: EventRegistry,
    bundle: ReplayBundle,
    settings: AppSettings,
    dependencies: RunnerDependencies,
    cache: ValidatedJsonCache,
    run_id: str,
    watchlist: Sequence[WatchlistEntry],
    account_mapping: Mapping[str, Any],
) -> _SubmissionOutcome:
    candidate_registry = _clone_registry(registry)
    sparse = (
        WarningCode.DOCUMENT_BACKED_SPARSE_INPUT
        in snapshot.warning_codes
    )
    working_snapshot = snapshot
    document_result: DocumentExtractionResult | None = None
    if sparse:
        document_result = _extract_document(
            disclosure=disclosure,
            snapshot=snapshot,
            bundle=bundle,
            settings=settings,
            dependencies=dependencies,
            cache=cache,
        )
        working_snapshot = _apply_document_snapshot_fields(
            snapshot,
            document_result,
            bundle,
        )
        if not all(
            working_snapshot.field_presence[field]
            for field in ("bond_round", "board_decision_date")
        ):
            raise _DocumentBackedInputError(
                "document-backed input lacks stable matching keys"
            )
        if disclosure.is_correction:
            original_id = _declared_link_original(
                bundle,
                disclosure.submission_id,
            )
            if original_id is None:
                raise _DocumentBackedInputError(
                    "document-backed correction has no declared original"
                )
            _require_corroborated_original_reference(
                bundle,
                document_result,
                original_id,
            )
            try:
                match = match_linked_correction(
                    disclosure,
                    working_snapshot,
                    candidate_registry,
                    original_id,
                )
            except ValueError as exc:
                raise _DocumentBackedInputError(
                    "document-backed correction could not match its original"
                ) from exc
        else:
            match = match_or_create_event(
                disclosure,
                working_snapshot,
                candidate_registry,
            )
    else:
        match = match_or_create_event(
            disclosure,
            working_snapshot,
            candidate_registry,
        )
    if match.event is None:
        return _SubmissionOutcome(
            registry=candidate_registry,
            processed=True,
            event_processed=False,
            event_id=None,
            warning_codes=tuple(match.warning_codes),
        )

    event = match.event
    if document_result is None:
        document_result = _extract_document(
            disclosure=disclosure,
            snapshot=working_snapshot,
            bundle=bundle,
            settings=settings,
            dependencies=dependencies,
            cache=cache,
        )
    if document_result.source != "not_required":
        enriched = _apply_document_result(
            working_snapshot,
            document_result,
        )
        event = _event_with_latest_snapshot(
            event,
            enriched,
            document_result=document_result,
        )

    existing_event_ids = {item.event_id for item in candidate_registry.events}
    if event.event_id in existing_event_ids:
        if event != next(
            item for item in candidate_registry.events if item.event_id == event.event_id
        ):
            candidate_registry = _replace_processed_event(
                candidate_registry,
                event,
            )
    else:
        candidate_registry = EventRegistry(
            events=[*candidate_registry.events, event]
        )
    _analyse_event(
        event=event,
        disclosure=disclosure,
        registry=candidate_registry,
        bundle=bundle,
        settings=settings,
        run_id=run_id,
        watchlist=watchlist,
        account_mapping=account_mapping,
    )
    return _SubmissionOutcome(
        registry=candidate_registry,
        processed=True,
        event_processed=True,
        event_id=event.event_id,
        warning_codes=tuple(document_result.warning_codes),
        document_ai_fallback_count=int(document_result.source == "unavailable"),
    )


def _replace_processed_event(
    registry: EventRegistry,
    event: CBEvent,
) -> EventRegistry:
    indexes = [
        index
        for index, current in enumerate(registry.events)
        if current.event_id == event.event_id
    ]
    if len(indexes) != 1:
        raise RunnerExecutionError(
            f"processed event is absent from registry: {event.event_id}"
        )
    current = registry.events[indexes[0]]
    prefix_length = len(current.submission_ids)
    if (
        current.corp_code != event.corp_code
        or current.original_submission_id != event.original_submission_id
        or event.submission_ids[:prefix_length] != current.submission_ids
    ):
        raise RunnerExecutionError(
            "processed event rewrote its committed identity"
        )
    events = list(registry.events)
    events[indexes[0]] = event
    try:
        return EventRegistry(events=events)
    except ValidationError as exc:
        raise RunnerExecutionError(
            f"processed event produced an invalid registry: {exc}"
        ) from exc


def _depends_on_failed_predecessor(
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    predecessor_disclosure: DisclosureSummary,
    predecessor_snapshot: CBSubmissionSnapshot,
) -> bool:
    if (
        not disclosure.is_correction
        or predecessor_disclosure.corp_code != disclosure.corp_code
    ):
        return False
    comparable_keys = [
        key
        for key in ("board_decision_date", "bond_round", "bond_kind")
        if getattr(snapshot, key) is not None
        and getattr(predecessor_snapshot, key) is not None
    ]
    return bool(comparable_keys) and all(
        getattr(snapshot, key) == getattr(predecessor_snapshot, key)
        for key in comparable_keys
    )


def _should_defer_correction(
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    registry: EventRegistry,
    failed_predecessors: Sequence[
        tuple[DisclosureSummary, CBSubmissionSnapshot]
    ],
    *,
    bundle: ReplayBundle | None = None,
) -> bool:
    if not disclosure.is_correction or not failed_predecessors:
        return False
    if bundle is not None:
        failed_ids = {
            item.submission_id
            for item, _ in failed_predecessors
        }
        for link in bundle.manifest.correction_links:
            if disclosure.submission_id not in link.correction_submission_ids:
                continue
            index = link.correction_submission_ids.index(
                disclosure.submission_id
            )
            declared_predecessors = {
                link.original_submission_id,
                *link.correction_submission_ids[:index],
            }
            if failed_ids.intersection(declared_predecessors):
                return True
    try:
        preview = match_or_create_event(
            disclosure,
            snapshot,
            _clone_registry(registry),
        )
    except Exception:
        # Let normal processing surface the actual matching error.
        return False
    if preview.event is not None:
        return any(
            predecessor_disclosure.is_correction
            and _failed_predecessor_matches_event(
                predecessor_disclosure,
                predecessor_snapshot,
                preview.event.event_id,
                registry,
            )
            for predecessor_disclosure, predecessor_snapshot in failed_predecessors
        )
    return any(
        _depends_on_failed_predecessor(
            disclosure,
            snapshot,
            predecessor_disclosure,
            predecessor_snapshot,
        )
        for predecessor_disclosure, predecessor_snapshot in failed_predecessors
    )


def _failed_predecessor_matches_event(
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    event_id: str,
    registry: EventRegistry,
) -> bool:
    try:
        preview = match_or_create_event(
            disclosure,
            snapshot,
            _clone_registry(registry),
        )
    except Exception:
        return False
    return preview.event is not None and preview.event.event_id == event_id


_INTEGER_DOCUMENT_FIELDS = frozenset(
    {
        "amount_krw",
        "conversion_price_krw",
        "use_of_proceeds.facility_krw",
        "use_of_proceeds.business_acquisition_krw",
        "use_of_proceeds.operating_krw",
        "use_of_proceeds.debt_repayment_krw",
        "use_of_proceeds.other_securities_acquisition_krw",
        "use_of_proceeds.other_krw",
        "collateral.amount_krw",
    }
)


def _apply_document_snapshot_fields(
    snapshot: CBSubmissionSnapshot,
    result: DocumentExtractionResult,
    bundle: ReplayBundle,
) -> CBSubmissionSnapshot:
    if result.source in {"unavailable", "not_required"} or result.extraction is None:
        raise _DocumentBackedInputError(
            "document-backed extraction is unavailable"
        )
    fields = result.extraction.snapshot_fields
    if not fields:
        raise _DocumentBackedInputError(
            "document-backed extraction has no snapshot fields"
        )
    document_path = f"documents/{snapshot.submission_id}.zip"
    try:
        artifact = bundle.runtime_artifact(document_path)
    except KeyError as exc:
        raise _DocumentBackedInputError(
            "document-backed source artifact is unavailable"
        ) from exc
    if artifact.role != "document":
        raise _DocumentBackedInputError(
            "document-backed source artifact has the wrong role"
        )

    payload = snapshot.model_dump(mode="python")
    presence = dict(payload["field_presence"])
    sources = dict(payload["sources"])
    raw_values = dict(payload["raw_values"])
    for field in fields:
        if presence[field.field]:
            raise _DocumentBackedInputError(
                "sparse snapshot unexpectedly contains a structured field"
            )
        value = _document_snapshot_value(field.field, field.value)
        if not _set_snapshot_path(payload, field.field, value):
            raise _DocumentBackedInputError(
                f"document snapshot field cannot be applied: {field.field}"
            )
        presence[field.field] = True
        sources[field.field] = SourceLocation(
            source_type="document_ai",
            source_submission_id=snapshot.submission_id,
            source_path=document_path,
            raw_sha256=artifact.sha256,
            page=field.source_page,
            section=field.source_section,
        )
        raw_values[field.field] = _document_json_value(field.value)
    payload["field_presence"] = presence
    payload["sources"] = sources
    payload["raw_values"] = raw_values
    payload["warning_codes"] = list(
        dict.fromkeys(
            [*snapshot.warning_codes, *result.warning_codes]
        )
    )
    try:
        return CBSubmissionSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise _DocumentBackedInputError(
            "document snapshot fields violate the canonical contract"
        ) from exc


def _document_snapshot_value(field: str, value: Any) -> Any:
    if field not in _INTEGER_DOCUMENT_FIELDS:
        return value
    if isinstance(value, bool):
        raise _DocumentBackedInputError(
            "document integer snapshot field cannot be boolean"
        )
    if isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise _DocumentBackedInputError(
                "document integer snapshot field must be integral"
            )
        return int(value)
    if isinstance(value, int):
        return value
    raise _DocumentBackedInputError(
        "document integer snapshot field has an invalid type"
    )


def _declared_link_original(
    bundle: ReplayBundle,
    correction_submission_id: str,
) -> str | None:
    for link in bundle.manifest.correction_links:
        if correction_submission_id in link.correction_submission_ids:
            return link.original_submission_id
    return None


def _require_corroborated_original_reference(
    bundle: ReplayBundle,
    result: DocumentExtractionResult,
    original_submission_id: str,
) -> None:
    extraction = result.extraction
    reference = (
        extraction.original_reference
        if extraction is not None
        else None
    )
    original = next(
        (
            disclosure
            for disclosure in bundle.disclosures
            if disclosure.submission_id == original_submission_id
        ),
        None,
    )
    if (
        original is None
        or reference is None
        or not original_reference_matches_receipt(
            reference.first_submission_date,
            original.receipt_date,
        )
    ):
        raise _DocumentBackedInputError(
            "document original reference does not corroborate the manifest link"
        )


def _extract_document(
    *,
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    bundle: ReplayBundle,
    settings: AppSettings,
    dependencies: RunnerDependencies,
    cache: ValidatedJsonCache,
) -> DocumentExtractionResult:
    document_artifacts = [
        artifact
        for artifact in bundle.runtime_artifacts
        if artifact.role == "document"
        and PurePosixPath(artifact.relative_path).stem == disclosure.submission_id
    ]
    if len(document_artifacts) > 1:
        raise RunnerExecutionError(
            f"multiple documents match submission {disclosure.submission_id}"
        )
    sparse = (
        WarningCode.DOCUMENT_BACKED_SPARSE_INPUT
        in snapshot.warning_codes
    )
    call_required = (
        (disclosure.is_correction or sparse)
        and bool(document_artifacts)
    )
    document_path: str | None = None
    document_bytes: bytes | None = None
    if document_artifacts:
        document_path = document_artifacts[0].relative_path
        document_bytes = bundle.artifact_bytes(document_path)
    request = DocumentExtractionRequest(
        case_id=bundle.case_id,
        mode=AiMode(settings.document_ai.mode),
        submission_id=disclosure.submission_id,
        document_path=document_path,
        document_bytes=document_bytes,
        call_required=call_required,
        structured_snapshot=snapshot,
    )
    return extract_document_with_cache(
        request,
        dependencies.document_extractor,
        cache,
        snapshot,
        extraction_schema_version=settings.document_ai.extraction_schema_version,
    )


def _apply_document_result(
    snapshot: CBSubmissionSnapshot,
    result: DocumentExtractionResult,
) -> CBSubmissionSnapshot:
    payload = snapshot.model_dump(mode="python")
    presence = dict(payload["field_presence"])
    sources = dict(payload["sources"])
    warnings = list(
        dict.fromkeys([*snapshot.warning_codes, *result.warning_codes])
    )

    if result.usable_changes and result.extraction is not None:
        for change in result.extraction.changed_fields:
            if presence[change.field]:
                continue
            if not _set_snapshot_path(payload, change.field, change.after):
                if WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE not in warnings:
                    warnings.append(WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE)
                continue
            presence[change.field] = True
            sources[change.field] = SourceLocation(
                source_type="document_ai",
                source_submission_id=snapshot.submission_id,
                page=change.source_page,
                section=change.source_section,
            )
            payload["raw_values"][change.field] = _document_json_value(
                change.after
            )

    conflicts = {
        conflict.field_path: conflict for conflict in snapshot.conflicts
    }
    conflicts.update(
        {conflict.field_path: conflict for conflict in result.conflicts}
    )
    for field_path in result.conflicts:
        path = field_path.field_path
        _clear_conflicted_path(
            payload,
            path,
            presence,
            sources,
            payload["raw_values"],
        )
        presence[path] = True
        sources.pop(path, None)

    payload["field_presence"] = presence
    payload["sources"] = sources
    payload["conflicts"] = list(conflicts.values())
    payload["warning_codes"] = warnings
    try:
        return CBSubmissionSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise RunnerExecutionError(
            f"Document AI enrichment produced an invalid snapshot: {exc}"
        ) from exc


def _apply_document_before(
    snapshot: CBSubmissionSnapshot,
    result: DocumentExtractionResult,
    *,
    source_submission_id: str,
) -> CBSubmissionSnapshot:
    if result.extraction is None:
        return snapshot
    payload = snapshot.model_dump(mode="python")
    presence = dict(payload["field_presence"])
    sources = dict(payload["sources"])
    conflicts = {
        conflict.field_path: conflict for conflict in snapshot.conflicts
    }
    warnings = list(snapshot.warning_codes)

    for change in result.extraction.changed_fields:
        source = SourceLocation(
            source_type="document_ai",
            source_submission_id=source_submission_id,
            page=change.source_page,
            section=change.source_section,
        )
        if change.field in conflicts:
            if WarningCode.STRUCTURED_DOCUMENT_CONFLICT not in warnings:
                warnings.append(WarningCode.STRUCTURED_DOCUMENT_CONFLICT)
            continue
        if presence[change.field]:
            structured_value = _snapshot_field_value(snapshot, change.field)
            if structured_value == change.before:
                continue
            structured_source = sources.get(change.field)
            if structured_source is None:
                raise RunnerExecutionError(
                    "present prior snapshot field has no source"
                )
            conflicts[change.field] = StructuredDocumentConflict(
                field_path=change.field,
                structured_candidate=ConflictCandidate(
                    value=_document_json_value(structured_value),
                    source=structured_source,
                ),
                document_candidate=ConflictCandidate(
                    value=_document_json_value(change.before),
                    source=source,
                ),
            )
            _clear_conflicted_path(
                payload,
                change.field,
                presence,
                sources,
                payload["raw_values"],
            )
            presence[change.field] = True
            sources.pop(change.field, None)
            if WarningCode.STRUCTURED_DOCUMENT_CONFLICT not in warnings:
                warnings.append(WarningCode.STRUCTURED_DOCUMENT_CONFLICT)
            continue
        if not _set_snapshot_path(payload, change.field, change.before):
            continue
        presence[change.field] = True
        sources[change.field] = source
        payload["raw_values"][change.field] = _document_json_value(
            change.before
        )

    payload["field_presence"] = presence
    payload["sources"] = sources
    payload["conflicts"] = list(conflicts.values())
    payload["warning_codes"] = warnings
    try:
        return CBSubmissionSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise RunnerExecutionError(
            "Document AI before-value enrichment produced an invalid snapshot"
        ) from exc


def _snapshot_field_value(
    snapshot: CBSubmissionSnapshot,
    path: str,
) -> Any:
    value: Any = snapshot
    for component in path.split("."):
        value = getattr(value, component) if value is not None else None
    return value


def _document_json_value(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _set_snapshot_path(payload: dict[str, Any], path: str, value: Any) -> bool:
    parts = path.split(".")
    if len(parts) == 1:
        payload[path] = (
            {}
            if path == "counterparty_metadata" and value is None
            else value
        )
        return True
    root, leaf = parts
    nested = payload.get(root)
    if root == "use_of_proceeds":
        assert isinstance(nested, dict)
        nested[leaf] = value
        return True
    if root == "collateral":
        if nested is None:
            if leaf != "exists":
                return False
            if value is None:
                payload[root] = None
                return True
            nested = {
                "exists": value,
                "collateral_type": None,
                "amount_krw": None,
                "provider": None,
                "beneficiary": None,
                "release_condition": None,
                "change_reason": None,
            }
            payload[root] = nested
        assert isinstance(nested, dict)
        nested[leaf] = value
        return True
    return False


def _clear_conflicted_path(
    payload: dict[str, Any],
    path: str,
    presence: dict[str, bool],
    sources: dict[str, Any],
    raw_values: dict[str, Any],
) -> None:
    parts = path.split(".")
    if len(parts) == 1:
        payload[path] = {} if path == "counterparty_metadata" else None
        return
    root, leaf = parts
    nested = payload.get(root)
    if root == "collateral" and leaf == "exists":
        payload[root] = None
        for candidate_path in tuple(presence):
            if candidate_path.startswith("collateral."):
                presence[candidate_path] = False
                sources.pop(candidate_path, None)
                raw_values.pop(candidate_path, None)
        return
    if isinstance(nested, dict):
        nested[leaf] = None


def _event_with_latest_snapshot(
    event: CBEvent,
    snapshot: CBSubmissionSnapshot,
    *,
    document_result: DocumentExtractionResult,
) -> CBEvent:
    history = [*event.snapshot_history[:-1], snapshot]
    if len(history) >= 2:
        history[-2] = _apply_document_before(
            history[-2],
            document_result,
            source_submission_id=snapshot.submission_id,
        )
    status = snapshot.status or event.status
    try:
        return CBEvent.model_validate(
            event.model_copy(
                update={
                    "latest_snapshot": snapshot,
                    "snapshot_history": history,
                    "status": status,
                }
            ).model_dump(mode="python")
        )
    except ValidationError as exc:
        raise RunnerExecutionError(
            f"Document AI enrichment produced an invalid event: {exc}"
        ) from exc


def _analyse_event(
    *,
    event: CBEvent,
    disclosure: DisclosureSummary,
    registry: EventRegistry,
    bundle: ReplayBundle,
    settings: AppSettings,
    run_id: str,
    watchlist: Sequence[WatchlistEntry],
    account_mapping: Mapping[str, Any],
) -> _EventAnalysis:
    selection = select_latest_financial_report(
        bundle.financial_candidates,
        disclosure,
    )
    financial_snapshot = None
    if selection.candidate is not None:
        rows = _financial_rows(
            bundle.artifact_bytes(selection.candidate.raw_rows_path),
            selection.candidate,
        )
        financial_snapshot = build_financial_snapshot(
            rows,
            selection,
            disclosure,
            account_mapping,
        )
    recent_events = _recent_events(
        event=event,
        registry=registry,
        fixture_history=bundle.history_events,
        lookback_days=settings.monitoring.recent_event_lookback_days,
    )
    corp_name = next(
        (
            item.corp_name
            for item in watchlist
            if item.corp_code == event.corp_code
        ),
        disclosure.corp_name,
    )
    warning_codes = list(selection.warnings)
    provisional: CorrectionChangeVector | None = None
    previous = None
    if event.correction_count:
        previous = event.snapshot_history[-2]
        provisional = CorrectionChangeVector(
            event_id=event.event_id,
            from_submission_id=previous.submission_id,
            to_submission_id=event.latest_submission_id,
        )
    context = AnalysisContext(
        run_id=run_id,
        scope=bundle.scope,
        corp_name=corp_name,
        event=event,
        current_snapshot=event.latest_snapshot,
        previous_snapshot=previous,
        financial_snapshot=financial_snapshot,
        recent_event_count=len(recent_events),
        recent_events=recent_events,
        recent_event_lookback_days=(
            settings.monitoring.recent_event_lookback_days
        ),
        f1_history_complete=True,
        change_vector=provisional,
        warning_codes=warning_codes,
    )
    evidence_builder = build_source_evidence_builder(context)
    evidence_builder.add_source(
        EvidenceDraft(
            run_id=run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.latest_submission_id,
            claim_code="FILING_DATE",
            source_type="event_registry",
            source_submission_id=event.latest_submission_id,
            field_or_account="latest_snapshot.receipt_date",
            normalized_value=event.latest_snapshot.receipt_date,
            unit="date",
        )
    )
    vector = None
    if previous is not None:
        vector = build_change_vector(
            event.event_id,
            previous,
            event.latest_snapshot,
            evidence_builder,
            settings.signals,
        )
        context = context.model_copy(update={"change_vector": vector})
    result = evaluate_signals(context, evidence_builder, settings.signals)
    # The report renders event identity, filing date, and visible result values
    # in addition to signal conclusions. Direct result roots must stay owned by
    # this event; F1 history from other events remains reachable only through
    # the current event's F1_COUNT calculation parent closure.
    result = result.model_copy(
        update={
            "evidence_ids": sorted(
                record.evidence_id
                for record in evidence_builder.records
                if record.event_id == event.event_id
                and record.corp_code == event.corp_code
            )
        }
    )
    evidence = tuple(
        record.model_copy(update={"stage": bundle.stage.name})
        for record in evidence_builder.records
    )
    return _EventAnalysis(
        event=event,
        result=result,
        evidence=evidence,
        vector=vector,
    )


def _failed_event_analysis(
    *,
    event: CBEvent,
    disclosure: DisclosureSummary | None,
    failure: _Failure,
    run_id: str,
    scope: AnalysisScope,
    stage: str,
    watchlist: Sequence[WatchlistEntry],
) -> _EventAnalysis:
    builder = EvidenceBuilder(run_id, replay_stage=stage)
    sources = [
        builder.add_source(
            EvidenceDraft(
                run_id=run_id,
                corp_code=event.corp_code,
                event_id=event.event_id,
                submission_id=event.latest_submission_id,
                claim_code=claim_code,
                source_type="event_registry",
                source_submission_id=event.latest_submission_id,
                field_or_account=field_or_account,
                normalized_value=value,
            )
        )
        for claim_code, field_or_account, value in (
            ("EVENT_ID", "event_id", event.event_id),
            (
                "LATEST_SUBMISSION",
                "latest_submission_id",
                event.latest_submission_id,
            ),
            (
                "FILING_DATE",
                "latest_snapshot.receipt_date",
                event.latest_snapshot.receipt_date,
            ),
        )
    ]
    failure_code = _failure_error_code(failure.error)
    calculation = builder.add_calculation(
        EvidenceDraft(
            run_id=run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.latest_submission_id,
            claim_code="FAILED_ANALYSIS",
            source_type="calculation",
            source_submission_id=event.latest_submission_id,
            field_or_account="data_quality",
            formula="terminal committed-event analysis failure",
            result={
                "data_quality": DataQuality.FAILED.value,
                "error_code": failure_code,
            },
        ),
        tuple(source.evidence_id for source in sources),
    )
    signals = [
        SignalEvaluation(
            code=code,
            evaluation_status=(
                EvaluationStatus.NOT_APPLICABLE
                if code == "F5" and event.correction_count == 0
                else EvaluationStatus.NOT_EVALUATED
            ),
        )
        for code in ("F1", "F2", "F3", "F4", "F5")
    ]
    corp_name = next(
        (
            item.corp_name
            for item in watchlist
            if item.corp_code == event.corp_code
        ),
        (
            disclosure.corp_name
            if disclosure is not None and disclosure.corp_name
            else event.corp_code
        ),
    )
    result = AnalysisResult(
        event_id=event.event_id,
        scope=scope,
        corp_code=event.corp_code,
        corp_name=corp_name,
        latest_submission_id=event.latest_submission_id,
        filing_date=event.latest_snapshot.receipt_date,
        review_priority=ReviewPriority.INFO,
        data_quality=DataQuality.FAILED,
        signals=signals,
        correction_count=event.correction_count,
        evidence_ids=sorted(
            [
                calculation.evidence_id,
                *(source.evidence_id for source in sources),
            ]
        ),
    )
    return _EventAnalysis(
        event=event,
        result=result,
        evidence=builder.records,
        vector=None,
    )


def _financial_rows(
    payload: bytes,
    candidate: FinancialReportCandidate,
) -> list[Mapping[str, object]]:
    try:
        decoded = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunnerExecutionError(f"invalid retained financial rows: {exc}") from exc
    request_context: Mapping[str, object] | None = None
    if isinstance(decoded, dict):
        raw_context = decoded.get("request_context")
        if raw_context is not None:
            if not isinstance(raw_context, dict):
                raise RunnerExecutionError(
                    "financial request_context must be an object"
                )
            request_context = raw_context
        decoded = decoded.get("list")
    if not isinstance(decoded, list) or any(
        not isinstance(row, dict) for row in decoded
    ):
        raise RunnerExecutionError(
            "retained financial rows must be a list or a list envelope"
        )
    if request_context is not None:
        required_context = {
            "corp_code",
            "business_year",
            "report_code",
            "fs_div",
            "raw_sha256",
        }
        if set(request_context) != required_context:
            raise RunnerExecutionError(
                "financial request_context has missing or unknown keys"
            )
        expected_context = {
            "corp_code": candidate.corp_code,
            "business_year": candidate.business_year,
            "report_code": candidate.report_code,
            "fs_div": candidate.fs_div,
        }
        if any(
            request_context[key] != value
            for key, value in expected_context.items()
        ):
            raise RunnerExecutionError(
                "financial request context conflicts with selected candidate"
            )
        raw_sha256 = request_context["raw_sha256"]
        if not isinstance(raw_sha256, str) or re.fullmatch(
            r"[0-9a-f]{64}",
            raw_sha256,
        ) is None:
            raise RunnerExecutionError(
                "financial request_context raw_sha256 is invalid"
            )
    elif not decoded or any(
        row.get("fs_div", row.get("fs_division")) is None for row in decoded
    ):
        raise RunnerExecutionError(
            "financial rows without division require request_context"
        )

    rows: list[Mapping[str, object]] = []
    for raw_row in decoded:
        row = dict(raw_row)
        marker = row.get("fs_div", row.get("fs_division"))
        if marker is not None and marker != candidate.fs_div:
            raise RunnerExecutionError(
                "financial row division conflicts with selected candidate"
            )
        if request_context is not None:
            row["fs_div"] = candidate.fs_div
        rows.append(row)
    return rows


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise json.JSONDecodeError(f"duplicate key: {key}", key, 0)
        result[key] = value
    return result


def _recent_events(
    *,
    event: CBEvent,
    registry: EventRegistry,
    fixture_history: Sequence[CBEvent],
    lookback_days: int,
) -> list[CBEvent]:
    state_submission_ids = {
        submission_id
        for item in registry.events
        for submission_id in item.submission_ids
    }
    combined: dict[str, CBEvent] = {
        item.event_id: item
        for item in fixture_history
        if not state_submission_ids.intersection(item.submission_ids)
    }
    combined.update({item.event_id: item for item in registry.events})
    earliest = date.fromordinal(
        max(
            date.min.toordinal(),
            event.latest_snapshot.receipt_date.toordinal()
            - max(1, lookback_days)
            + 1,
        )
    )
    return sorted(
        (
            item
            for item in combined.values()
            if item.corp_code == event.corp_code
            and earliest
            <= item.snapshot_history[0].receipt_date
            <= event.latest_snapshot.receipt_date
        ),
        key=lambda item: item.event_id,
    )


def _build_solar_request(analysis: _EventAnalysis) -> SolarRequest:
    signals = [
        SolarSignal(
            code=signal.code,
            statement=_signal_statement(signal.code),
            evidence_ids=signal.evidence_ids,
        )
        for signal in analysis.result.signals
        if signal.evaluation_status == "triggered"
    ]
    return SolarRequest(
        company=analysis.result.corp_name,
        event_id=analysis.event.event_id,
        review_priority=analysis.result.review_priority,
        data_quality=analysis.result.data_quality,
        signals=signals,
        changes=list(analysis.vector.changes) if analysis.vector is not None else [],
        warnings=analysis.result.warning_codes,
        allowed_claims=[
            "공개 공시와 검증된 계산에서 관찰된 사실만 설명합니다.",
            f"검토 기준일은 {analysis.result.filing_date.isoformat()}입니다.",
        ],
        forbidden_claims=["투자 추천", "부도 예측", "원인 확정"],
    )


def _signal_statement(code: str) -> str:
    return f"{code} 규칙이 충족되었습니다."


def _has_grounded_narrative_input(request: SolarRequest) -> bool:
    return any(signal.evidence_ids for signal in request.signals) or any(
        change.evidence_ids for change in request.changes
    )


def _failure_error_code(error: Exception) -> str:
    name = re.sub(
        r"(?<!^)(?=[A-Z])",
        "_",
        error.__class__.__name__,
    ).upper()
    name = re.sub(r"[^A-Z0-9_]", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    if not name or not name[0].isalpha():
        name = f"ERROR_{name}" if name else "UNKNOWN_ERROR"
    return name[:64].rstrip("_")


def _company_counts(
    results: Sequence[AnalysisResult],
    failures: Sequence[_Failure],
    *,
    partial_corps: set[str],
    company_universe: set[str],
) -> tuple[int, int, int]:
    result_by_corp: dict[str, list[AnalysisResult]] = {}
    for result in results:
        result_by_corp.setdefault(result.corp_code, []).append(result)
    failed_corps = {failure.corp_code for failure in failures}
    observed = set(result_by_corp) | failed_corps | partial_corps
    outside = observed - company_universe
    if outside:
        raise RunnerExecutionError(
            "company result is outside the active analysis scope: "
            + ", ".join(sorted(outside))
        )
    succeeded = partial = failed = 0
    for corp_code in company_universe:
        corp_results = result_by_corp.get(corp_code, [])
        failed_without_valid_result = (
            corp_code in failed_corps
            and (
                not corp_results
                or all(
                    result.data_quality is DataQuality.FAILED
                    for result in corp_results
                )
            )
        )
        if failed_without_valid_result:
            failed += 1
        elif corp_code in partial_corps:
            partial += 1
        elif corp_code in failed_corps or any(
            result.data_quality is not DataQuality.COMPLETE
            for result in corp_results
        ):
            partial += 1
        else:
            succeeded += 1
    return succeeded, partial, failed


def _publish_outputs(
    reporter: Any,
    bundle: ReportingBundle,
    output_root: Path,
) -> OutputManifest:
    if callable(reporter):
        result = reporter(bundle, output_root)
    elif callable(getattr(reporter, "write_outputs", None)):
        result = reporter.write_outputs(bundle, output_root)
    else:
        raise RunnerValidationError("reporter is not callable")
    if not isinstance(result, OutputManifest):
        try:
            result = OutputManifest.model_validate(result)
        except (ValidationError, TypeError, ValueError) as exc:
            raise RunnerExecutionError(
                f"reporter returned an invalid output manifest: {exc}"
            ) from exc
    return result


def _clone_registry(registry: EventRegistry) -> EventRegistry:
    if not isinstance(registry, EventRegistry):
        raise RunnerValidationError("state store returned an invalid event registry")
    try:
        return EventRegistry.model_validate(registry.model_dump(mode="python"))
    except (ValidationError, TypeError, ValueError) as exc:
        raise RunnerValidationError(f"invalid committed event registry: {exc}") from exc


def _rollback_registry_events(
    working: EventRegistry,
    committed: EventRegistry,
    event_ids: set[str],
) -> EventRegistry:
    committed_by_id = {event.event_id: event for event in committed.events}
    retained = [
        event
        for event in working.events
        if event.event_id not in event_ids
    ]
    retained.extend(
        committed_by_id[event_id]
        for event_id in sorted(event_ids)
        if event_id in committed_by_id
    )
    try:
        return EventRegistry(
            events=sorted(retained, key=lambda event: event.event_id)
        )
    except ValidationError as exc:  # pragma: no cover - defensive
        raise RunnerExecutionError(
            f"could not roll back failed event analysis: {exc}"
        ) from exc


def _model_hash(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
