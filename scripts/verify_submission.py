"""Offline, fail-closed submission gate for the SignalDART Replay package."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

if __package__ in {None, ""}:
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root))
    sys.path.insert(0, str(project_root / "src"))

from signaldart.config import load_settings, load_watchlist
from signaldart.output_contracts import (
    EVIDENCE_HEADERS,
    OUTPUT_FILENAMES,
    PORTFOLIO_HEADERS,
    SIGNAL_HEADERS,
    OutputManifest,
    validate_reporting_bundle,
)
from signaldart.replay_loader import (
    load_replay_case,
    verify_manifest_checksums,
)
from signaldart.reporting import (
    ANALYSIS_HEADINGS,
    DISCLAIMER,
    validate_outputs,
    write_outputs,
)
from signaldart.runner import run_replay
from signaldart.schemas import (
    AnalysisScope,
    ChangeDimension,
    EvaluationStatus,
    EventRegistry,
    ReplayBundle,
    ReplayManifest,
    ReplayRunRequest,
    ReplayState,
    ReportingBundle,
    RunLog,
    RunnerDependencies,
    WarningCode,
)

_SOURCE_ROOT = Path(__file__).resolve().parents[1]


CHECKS = (
    "exactly_eight_active_companies",
    "unique_eight_digit_corp_codes",
    "cb_only_scope",
    "fixture_checksums_and_real_submission_ids",
    "no_future_financials",
    "six_output_schemas",
    "triggered_evidence_coverage_100_pct",
    "report_numeric_traceability_100_pct",
    "rerun_duplicate_rate_0_pct",
    "pilot_watchlist_scope_mix_0",
    "prohibited_claim_count_0",
    "secret_scan_clean",
    "readme_commands_executable",
    "no_live_capability_claim",
)

_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", re.ASCII)
_CORP_CODE = re.compile(r"^[0-9]{8}$", re.ASCII)
_SUBMISSION_ID = re.compile(r"^[0-9]{14}$", re.ASCII)
_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_PILOT_CORRECTION_IDS = (
    "20240124000510",
    "20240326000996",
    "20230922000345",
    "20230726000521",
    "20221205000341",
    "20221206000200",
    "20240517000384",
    "20240110000572",
)
_PILOT_CASE_IDS = tuple(
    (
        "pilot_date_advanced_20240124000510",
        "pilot_purpose_reallocation_20240326000996",
        "pilot_payment_delay_20230922000345",
        "pilot_maturity_change_20230726000521",
        "pilot_option_chain_20221205000341",
        "pilot_amount_dual_threshold_20221206000200",
        "pilot_collateral_20240517000384",
        "pilot_counterparty_metadata_20240110000572",
    )
)
_PILOT_CASE_CORRECTIONS = dict(
    zip(_PILOT_CASE_IDS, _PILOT_CORRECTION_IDS, strict=True)
)
_CORRECTION_REPLAY_CASE_ID = "watchlist-8-correction-replay-20260728"
_CORRECTION_REPLAY_SUBMISSION_IDS = (
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
)
_APPROVED_REAL_GOLDEN_CASE_IDS = frozenset(
    {
        *_PILOT_CASE_IDS,
        _CORRECTION_REPLAY_CASE_ID,
    }
)
_PLACEHOLDER_COMPANY = re.compile(
    r"(?:example|synthetic|placeholder|dummy|sample|test company|예시|가상)",
    re.IGNORECASE,
)
_COMMON_SECRET = re.compile(
    r"(?:"
    r"sk-(?:live|proj)-[A-Za-z0-9_-]{16,}"
    r"|sk_live_[A-Za-z0-9_-]{16,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|xox[baprs]-[0-9A-Za-z-]{16,}"
    r"|gh[pousr]_[0-9A-Za-z]{20,}"
    r")"
)
_BEARER_SECRET = re.compile(
    r"\bBearer[ \t]+[A-Za-z0-9._~+/=-]{16,}",
    re.IGNORECASE,
)
_QUERY_SECRET = re.compile(
    r"https?://[^\s\"'<>]+[?&](?:api_?key|key|token|crtfc_key)="
    r"([^&\s\"'<>]+)",
    re.IGNORECASE,
)
_PROHIBITED_OUTPUT = (
    re.compile(r"이 기업은 위험(?:하다|합니다)"),
    re.compile(r"부도 (?:가능성|확률)(?:이|은|가)? 높"),
    re.compile(r"(?:주식을? )?(?:매수|매도)(?:해야|하라|추천|권고)"),
    re.compile(r"CB 발행 때문에 주가가 (?:상승|하락)"),
    re.compile(r"거래(?:를| 또는 계약을)? 중단(?:해야|하라|권고)"),
    re.compile(r"법률 위반(?:이다|입니다|으로 확정)"),
)
_POSITIVE_CAPABILITY_CLAIMS = (
    re.compile(r"--mode[ \t]+live", re.IGNORECASE),
    re.compile(r"\blive[ \t]+and[ \t]+replay\b", re.IGNORECASE),
    re.compile(
        r"(?:OpenDART[ \t]*)?"
        r"(?:실시간[ \t]*(?:모니터링|감시)|예약[ \t]*실행|스케줄(?:링)?|"
        r"(?:외부[ \t]*)?알림|대시보드|데이터베이스(?:[ \t]*저장)?)"
        r"(?:을|를|이|가|은|는)?[ \t]*"
        r"(?:지원(?:합니다|한다|함)|제공(?:합니다|한다|함)|"
        r"전송(?:합니다|한다|함)|가능(?:합니다|하다|함))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:supports?|provides?|offers?)[ \t]+"
        r"(?:live[ \t]+monitoring|real[- ]time[ \t]+monitoring|"
        r"scheduling|alerts?|dashboards?|databases?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:a[ \t]+)?"
        r"(?:live[ \t]+monitoring|real[- ]time[ \t]+monitoring|"
        r"scheduling|alerts?|dashboards?|databases?)"
        r"(?:[ \t]+and[ \t]+(?:a[ \t]+)?"
        r"(?:live[ \t]+monitoring|real[- ]time[ \t]+monitoring|"
        r"scheduling|alerts?|dashboards?|databases?))*"
        r"[ \t]+(?:is|are)[ \t]+(?:supported|provided|available)\b",
        re.IGNORECASE,
    ),
)
_SKIP_SECRET_DIRECTORIES = {
    ".git",
    ".worktrees",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
}
_SKIP_SECRET_RELATIVE_DIRECTORIES = {
    # Local implementation reports are ignored by Git and are not submission
    # content. Other .superpowers paths remain in scope for the secret scan.
    ".superpowers/sdd",
}


class SubmissionVerificationError(RuntimeError):
    """A submission check cannot honestly pass."""


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects ambiguous duplicate mapping keys."""

    def construct_mapping(
        self,
        node: yaml.nodes.MappingNode,
        deep: bool = False,
    ) -> dict[Any, Any]:
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as exc:
                raise SubmissionVerificationError(
                    "YAML mapping contains an unhashable key"
                ) from exc
            if duplicate:
                raise SubmissionVerificationError(f"duplicate YAML key: {key}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


class _GoldenModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _HumanVerification(_GoldenModel):
    status: Literal["human_verified"]
    reviewer: str = Field(min_length=1)
    verified_at: datetime


class _GoldenChange(_GoldenModel):
    field: str = Field(min_length=1)
    before: Any
    after: Any
    direction: Literal[
        "increase",
        "decrease",
        "delayed",
        "advanced",
        "appeared",
        "disappeared",
        "changed",
    ] | None = None
    delta_days: int | None = None
    absolute_change_krw: int | None = Field(default=None, ge=0)
    relative_change_pct: Any | None = None
    material: bool | None = None


class _GoldenStage(_GoldenModel):
    event_id: str = Field(min_length=1)
    correction_count: int = Field(ge=0)
    signals: dict[
        Literal["F1", "F2", "F3", "F4", "F5"],
        EvaluationStatus,
    ] = Field(min_length=1)
    expected_evidence_claims: tuple[str, ...] = Field(min_length=1)
    material_changes: tuple[_GoldenChange, ...]
    expected_changed_dimensions: tuple[ChangeDimension, ...]
    expected_warnings: tuple[WarningCode, ...]
    portfolio_counts: dict[str, int] = Field(min_length=1)


class _GoldenExpectation(_GoldenModel):
    schema_version: Literal["1.0"]
    case_id: str = Field(min_length=1)
    verification: _HumanVerification
    stages: dict[Literal["T1", "T2"], _GoldenStage]


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    passed: bool
    detail: str

    def line(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        return f"{status} {self.name}: {self.detail}"


@dataclass(frozen=True, slots=True)
class _Attempt:
    value: Any | None
    error: str | None

    def require(self, label: str) -> Any:
        if self.error is not None:
            raise SubmissionVerificationError(f"{label}: {self.error}")
        return self.value


@dataclass(frozen=True, slots=True)
class _CapturedRun:
    replay_bundle: ReplayBundle
    reporting_bundle: ReportingBundle
    manifest: OutputManifest
    run_log: RunLog
    files: dict[str, bytes]
    reopened_validated: bool


@dataclass(frozen=True, slots=True)
class _Acceptance:
    runs: tuple[_CapturedRun, ...]
    states: tuple[ReplayState, ...]
    registries: tuple[EventRegistry, ...]
    fixture_hashes_before: dict[str, str]
    fixture_hashes_after: dict[str, str]
    manifest_hash: str


class _CapturingReporter:
    def __init__(self) -> None:
        self.captures: list[tuple[ReportingBundle, OutputManifest, dict[str, bytes]]] = []

    def __call__(
        self,
        bundle: ReportingBundle,
        output_root: Path,
    ) -> OutputManifest:
        manifest = write_outputs(bundle, output_root)
        validate_outputs(manifest, bundle)
        files = {
            name: manifest.path(name).read_bytes()
            for name in OUTPUT_FILENAMES
        }
        self.captures.append((bundle, manifest, files))
        return manifest


class _Verifier:
    def __init__(
        self,
        project_root: Path,
        case_id: str,
        *,
        allow_synthetic: bool,
    ) -> None:
        self.project_root = project_root.resolve()
        self.case_id = case_id
        self.allow_synthetic = allow_synthetic

    @cached_property
    def config_path(self) -> Path:
        return self.project_root / "config" / "config.yaml"

    @cached_property
    def settings_attempt(self) -> _Attempt:
        try:
            return _Attempt(load_settings(self.config_path), None)
        except Exception as exc:
            return _Attempt(None, _short_error(exc))

    @cached_property
    def settings(self) -> Any:
        return self.settings_attempt.require("PENDING settings")

    @cached_property
    def watchlist_path(self) -> Path:
        return _submission_path(
            self.settings.monitoring.watchlist_path,
            self.project_root,
            label="watchlist",
        )

    @cached_property
    def watchlist_attempt(self) -> _Attempt:
        try:
            return _Attempt(
                load_watchlist(
                    self.watchlist_path,
                    self.settings.monitoring.required_active_company_count,
                ),
                None,
            )
        except Exception as exc:
            return _Attempt(None, _short_error(exc))

    @cached_property
    def watchlist(self) -> tuple[Any, ...]:
        return self.watchlist_attempt.require("PENDING watchlist")

    @cached_property
    def cases_root(self) -> Path:
        return _submission_path(
            self.settings.replay.cases_root,
            self.project_root,
            label="Replay cases",
        )

    @cached_property
    def case_root(self) -> Path:
        candidate = self.cases_root / self.case_id
        if candidate.is_symlink():
            raise SubmissionVerificationError("Replay case directory cannot be a symlink")
        resolved = candidate.resolve(strict=False)
        if resolved.parent != self.cases_root:
            raise SubmissionVerificationError("Replay case escaped cases_root")
        if not resolved.is_dir():
            raise SubmissionVerificationError("PENDING Replay case directory is absent")
        return resolved

    @cached_property
    def manifest_attempt(self) -> _Attempt:
        try:
            manifest_path = self.case_root / "manifest.yaml"
            if manifest_path.is_symlink() or not manifest_path.is_file():
                raise SubmissionVerificationError(
                    "manifest.yaml must be an immediate regular file"
                )
            payload = _normalize_manifest_payload(
                _load_yaml_mapping(manifest_path)
            )
            manifest = ReplayManifest.model_validate(payload)
            if manifest.case_id != self.case_id:
                raise SubmissionVerificationError(
                    "manifest case_id does not match requested case"
                )
            verify_manifest_checksums(self.case_root, manifest.files)
            return _Attempt(manifest, None)
        except Exception as exc:
            return _Attempt(None, _short_error(exc))

    @cached_property
    def manifest(self) -> ReplayManifest:
        return self.manifest_attempt.require("PENDING manifest/checksum validation")

    @cached_property
    def expected_mapping(self) -> dict[str, Any]:
        expected_path = self.case_root / "expected.yaml"
        if expected_path.is_symlink() or not expected_path.is_file():
            raise SubmissionVerificationError("PENDING human expected.yaml is absent")
        return _load_yaml_mapping(expected_path)

    @cached_property
    def golden_expectation(self) -> _GoldenExpectation:
        return _load_golden_expectation(self.case_root, self.case_id)

    @cached_property
    def sources_text(self) -> str:
        path = self.project_root / "references" / "sources-and-licenses.md"
        if path.is_symlink() or not path.is_file():
            raise SubmissionVerificationError(
                "PENDING references/sources-and-licenses.md is absent"
            )
        return path.read_text(encoding="utf-8")

    @cached_property
    def bundles_attempt(self) -> _Attempt:
        try:
            bundles = tuple(
                load_replay_case(self.cases_root, self.case_id, stage.name)
                for stage in self.manifest.stages
            )
            if not bundles:
                raise SubmissionVerificationError("manifest has no Replay stages")
            return _Attempt(bundles, None)
        except Exception as exc:
            return _Attempt(None, _short_error(exc))

    @cached_property
    def bundles(self) -> tuple[ReplayBundle, ...]:
        return self.bundles_attempt.require("PENDING Replay fixture validation")

    @cached_property
    def acceptance_attempt(self) -> _Attempt:
        try:
            return _Attempt(self._execute_acceptance(), None)
        except Exception as exc:
            return _Attempt(None, _short_error(exc))

    @cached_property
    def acceptance(self) -> _Acceptance:
        return self.acceptance_attempt.require("PENDING offline T1/T2/T2 acceptance")

    def check_exactly_eight_active_companies(self) -> str:
        watchlist = self.watchlist
        if len(watchlist) != 8:
            raise SubmissionVerificationError("active company count is not exactly 8")
        return "8 active watchlist companies validated"

    def check_unique_eight_digit_corp_codes(self) -> str:
        codes = [entry.corp_code for entry in self.watchlist]
        if len(codes) != 8 or len(set(codes)) != 8:
            raise SubmissionVerificationError("corp_code values are not eight unique values")
        if any(_CORP_CODE.fullmatch(code) is None for code in codes):
            raise SubmissionVerificationError(
                "corp_code must use exactly eight ASCII digits"
            )
        return "8 unique ASCII eight-digit corp_codes validated"

    def check_cb_only_scope(self) -> str:
        if (
            self.settings.monitoring.target_filing_type
            != "convertible_bond_issuance_decision"
        ):
            raise SubmissionVerificationError("configured filing type is not CB-only")
        disclosures = [
            disclosure
            for bundle in self.bundles
            for disclosure in bundle.disclosures
        ]
        if not disclosures:
            raise SubmissionVerificationError("Replay case contains no disclosures")
        if any(
            disclosure.normalized_type
            != "convertible_bond_issuance_decision"
            for disclosure in disclosures
        ):
            raise SubmissionVerificationError("Replay case contains a non-CB disclosure")
        return f"{len({item.submission_id for item in disclosures})} CB submissions validated"

    def check_fixture_checksums_and_real_submission_ids(self) -> str:
        manifest = self.manifest
        bundles = self.bundles
        stage_names = {stage.name for stage in manifest.stages}
        if not {"T1", "T2"}.issubset(stage_names):
            raise SubmissionVerificationError("manifest must contain T1 and T2")
        submission_ids = {
            submission_id
            for stage in manifest.stages
            for submission_id in stage.visible_submission_ids
        }
        if len(submission_ids) < 2 or any(
            _SUBMISSION_ID.fullmatch(value) is None
            for value in submission_ids
        ):
            raise SubmissionVerificationError(
                "manifest requires at least two ASCII 14-digit submission IDs"
            )
        if any(bundle.case_id != self.case_id for bundle in bundles):
            raise SubmissionVerificationError("loaded Replay bundle has wrong case_id")
        self._validate_source_and_expectation_gate(submission_ids)
        return (
            f"{len(manifest.files)} manifest hashes and "
            f"{len(submission_ids)} submission IDs validated"
        )

    def check_no_future_financials(self) -> str:
        acceptance = self.acceptance
        checked = 0
        for capture in acceptance.runs:
            candidates = {
                candidate.financial_submission_id: candidate.receipt_date
                for candidate in capture.replay_bundle.financial_candidates
            }
            filing_by_event = {
                result.event_id: result.filing_date
                for result in capture.reporting_bundle.results
            }
            for evidence in capture.reporting_bundle.evidence:
                source_id = evidence.source_submission_id
                if source_id not in candidates:
                    continue
                if evidence.event_id not in filing_by_event:
                    raise SubmissionVerificationError(
                        "financial evidence has no result filing-date context"
                    )
                checked += 1
                if candidates[source_id] > filing_by_event[evidence.event_id]:
                    raise SubmissionVerificationError(
                        "financial evidence was received after its target filing"
                    )
        if checked == 0:
            raise SubmissionVerificationError(
                "no selected financial evidence was available to verify"
            )
        return f"{checked} financial evidence references respect filing cutoffs"

    def check_six_output_schemas(self) -> str:
        acceptance = self.acceptance
        if len(acceptance.runs) != 3:
            raise SubmissionVerificationError("acceptance did not produce three runs")
        for capture in acceptance.runs:
            if tuple(capture.files) != OUTPUT_FILENAMES:
                raise SubmissionVerificationError(
                    "a run did not contain the exact ordered six outputs"
                )
            _validate_capture_files(capture)
        return "exact six-file schema validated for T1, T2, and T2 rerun"

    def check_triggered_evidence_coverage_100_pct(self) -> str:
        triggered = 0
        for capture in self.acceptance.runs:
            validate_reporting_bundle(capture.reporting_bundle)
            known = {
                record.evidence_id
                for record in capture.reporting_bundle.evidence
            }
            for result in capture.reporting_bundle.results:
                for signal in result.signals:
                    if signal.evaluation_status is not EvaluationStatus.TRIGGERED:
                        continue
                    triggered += 1
                    if not signal.evidence_ids or not set(signal.evidence_ids).issubset(
                        known
                    ):
                        raise SubmissionVerificationError(
                            f"{signal.code} has incomplete evidence"
                        )
        if triggered == 0:
            raise SubmissionVerificationError(
                "no triggered signal exists; coverage cannot pass vacuously"
            )
        return f"{triggered}/{triggered} triggered signals resolve evidence"

    def check_report_numeric_traceability_100_pct(self) -> str:
        captures = self.acceptance.runs
        if not captures or any(not capture.reopened_validated for capture in captures):
            raise SubmissionVerificationError(
                "a report was not re-rendered and claim-ledger validated"
            )
        if not self.allow_synthetic:
            self._validate_golden_outputs(captures)
        return "all three runs passed reopened typed claim-ledger validation"

    def check_rerun_duplicate_rate_0_pct(self) -> str:
        acceptance = self.acceptance
        if len(acceptance.runs) != 3:
            raise SubmissionVerificationError("expected exactly T1, T2, T2")
        stages = tuple(run.run_log.stage for run in acceptance.runs)
        if stages != ("T1", "T2", "T2"):
            raise SubmissionVerificationError("acceptance stage sequence is not T1/T2/T2")
        if self.allow_synthetic or self.case_id in {
            *_PILOT_CASE_IDS,
            _CORRECTION_REPLAY_CASE_ID,
        }:
            _validate_correction_event_continuity(acceptance)
        first, second, rerun = acceptance.runs
        t1_visible = set(first.replay_bundle.stage.visible_submission_ids)
        t2_visible = set(second.replay_bundle.stage.visible_submission_ids)
        if not t1_visible or not t1_visible < t2_visible:
            raise SubmissionVerificationError("T2 must add submissions to cumulative T1")
        if first.run_log.new_submissions_found != len(t1_visible):
            raise SubmissionVerificationError("T1 did not process its visible submissions")
        if second.run_log.new_submissions_found != len(t2_visible - t1_visible):
            raise SubmissionVerificationError("T2 did not process only newly visible submissions")
        if rerun.run_log.new_submissions_found != 0 or rerun.run_log.events_processed != 0:
            raise SubmissionVerificationError("same-T2 rerun produced new work")
        if rerun.run_log.duplicate_submissions_skipped != len(t2_visible):
            raise SubmissionVerificationError("same-T2 rerun duplicate count is wrong")
        if len({run.run_log.output_path for run in acceptance.runs}) != 3:
            raise SubmissionVerificationError("run output paths are not unique")
        second_state, third_state = acceptance.states[1], acceptance.states[2]
        config_hashes = {
            state.config_hash
            for state in acceptance.states
        }
        if (
            len(config_hashes) != 1
            or any(_SHA256.fullmatch(value) is None for value in config_hashes)
        ):
            raise SubmissionVerificationError(
                "runner state did not retain one valid config/watchlist hash"
            )
        if (
            third_state.last_completed_stage != "T2"
            or third_state.last_run_id != rerun.run_log.run_id
            or third_state.manifest_hash != acceptance.manifest_hash
        ):
            raise SubmissionVerificationError(
                "committed state metadata does not match the verified rerun"
            )
        if (
            second_state.event_registry_sha256
            != third_state.event_registry_sha256
            or acceptance.registries[1] != acceptance.registries[2]
        ):
            raise SubmissionVerificationError("same-T2 rerun changed event registry")
        processed = set(third_state.processed_submission_ids)
        registry_submissions = {
            item
            for event in acceptance.registries[2].events
            for item in event.submission_ids
        }
        if processed != t2_visible or registry_submissions != t2_visible:
            raise SubmissionVerificationError(
                "state, registry, and T2 visibility do not agree"
            )
        for name in ("signals.csv", "evidence.csv"):
            second_rows = _logical_csv_rows(second.files[name])
            rerun_rows = _logical_csv_rows(rerun.files[name])
            if len(rerun_rows) != len(set(rerun_rows)):
                raise SubmissionVerificationError(
                    f"same-T2 rerun contains duplicate logical rows in {name}"
                )
            if rerun_rows != second_rows:
                raise SubmissionVerificationError(
                    f"same-T2 rerun changed deterministic rows in {name}"
                )
        return "same-T2 rerun has 0 new work, 0 duplicate rows, and unchanged state"

    def check_pilot_watchlist_scope_mix_0(self) -> str:
        for capture in self.acceptance.runs:
            context_scope = capture.reporting_bundle.run_context.scope
            if any(
                result.scope is not context_scope
                for result in capture.reporting_bundle.results
            ):
                raise SubmissionVerificationError("result crossed its Replay scope")
            identities: set[tuple[AnalysisScope, str, object]] = set()
            for analysis in capture.reporting_bundle.portfolio_analyses:
                for metric in analysis.metrics:
                    identity = (metric.scope, metric.metric_code, metric.dimension)
                    if identity in identities:
                        raise SubmissionVerificationError(
                            "portfolio metric identity mixed within a scope"
                        )
                    identities.add(identity)
            if context_scope not in {
                analysis.scope
                for analysis in capture.reporting_bundle.portfolio_analyses
            }:
                raise SubmissionVerificationError(
                    "current scope has no portfolio analysis"
                )
        if not self.allow_synthetic:
            self._validate_real_scope_inventory()
            return "8 pilot cases and the watchlist case retain separate scopes"
        return "controlled synthetic run retained one explicit non-mixed scope"

    def check_prohibited_claim_count_0(self) -> str:
        scanned = 0
        for capture in self.acceptance.runs:
            for name in ("daily_review.md", "analysis_findings.md"):
                text = capture.files[name].decode("utf-8")
                scanned += 1
                if any(pattern.search(text) for pattern in _PROHIBITED_OUTPUT):
                    raise SubmissionVerificationError(
                        f"prohibited decision language found in {name}"
                    )
        if scanned == 0:
            raise SubmissionVerificationError("no generated report was available")
        return f"0 prohibited claims across {scanned} generated reports"

    def check_secret_scan_clean(self) -> str:
        findings = _scan_secrets(self.project_root)
        if findings:
            raise SubmissionVerificationError(
                "secret-like value found in " + ", ".join(findings)
            )
        return "no .env, key-prefix, bearer, or query-secret value found"

    def check_readme_commands_executable(self) -> str:
        readme_path = self.project_root / "README.md"
        if not readme_path.is_file() or readme_path.is_symlink():
            raise SubmissionVerificationError("README.md is absent or unsafe")
        readme = readme_path.read_text(encoding="utf-8")
        required = (
            "python -m pip install -e .",
            "python scripts/collect_fixtures.py",
            "python scripts/run_agent.py --case-id <verified-case-id> --stage T1 --reset-state",
            "python scripts/run_agent.py --case-id <verified-case-id> --stage T2",
            'python -m pytest -q -m "not integration"',
            "python -m pytest -q -m integration",
            "python scripts/verify_submission.py --case-id <verified-case-id>",
        )
        missing = [command for command in required if command not in readme]
        if missing:
            raise SubmissionVerificationError("README is missing an executable command")
        if "Task 15" not in readme or "명시적 opt-in" not in readme:
            raise SubmissionVerificationError(
                "README omits real-data or integration prerequisites"
            )
        for script_name in (
            "run_agent.py",
            "collect_fixtures.py",
        ):
            script = self.project_root / "scripts" / script_name
            if script.is_symlink() or not script.is_file():
                raise SubmissionVerificationError(
                    f"documented script is absent: {script_name}"
                )

        from scripts.collect_fixtures import build_parser as collector_parser
        from scripts.run_agent import build_parser as runner_parser

        runner = runner_parser()
        runner_options = {
            option
            for action in runner._actions
            for option in action.option_strings
        }
        if runner_options != {
            "-h",
            "--help",
            "--config",
            "--case-id",
            "--stage",
            "--reset-state",
        }:
            raise SubmissionVerificationError("runner CLI surface drifted")
        runner.parse_args(["--case-id", "safe-case", "--stage", "T1"])

        collector_parser().parse_args(
            [
                "--case-id",
                "safe-case",
                "--corp-code",
                "00126380",
                "--start",
                "2026-01-01",
                "--end",
                "2026-01-31",
                "--first-receipt-start",
                "2025-01-01",
                "--first-receipt-end",
                "2026-01-31",
                "--output-root",
                "collector-output",
            ]
        )
        return "README commands match the installed Replay and collector parsers"

    def check_no_live_capability_claim(self) -> str:
        paths = (
            "SKILL.md",
            "AGENTS.md",
            "README.md",
            "PRD.md",
            "references/claim-boundary.md",
        )
        documents: dict[str, str] = {}
        for relative in paths:
            path = self.project_root / relative
            if path.is_symlink() or not path.is_file():
                raise SubmissionVerificationError(f"required document absent: {relative}")
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                raise SubmissionVerificationError(f"required document is empty: {relative}")
            documents[relative] = text
        combined = "\n".join(documents.values())
        if "--case-id" not in combined or not all(
            name in combined for name in OUTPUT_FILENAMES
        ):
            raise SubmissionVerificationError(
                "Replay contract is incomplete; capability scan cannot pass vacuously"
            )
        for relative, text in documents.items():
            if _contains_positive_capability_claim(text):
                raise SubmissionVerificationError(
                    f"unsupported capability claim found in {relative}"
                )
        if "Replay-only" not in combined or "지원하지 않" not in combined:
            raise SubmissionVerificationError(
                "documents do not state the Replay-only non-goals"
            )
        return "no Live, schedule, alert, dashboard, or database support claim"

    def _validate_source_and_expectation_gate(
        self,
        submission_ids: set[str],
    ) -> None:
        expected = self.expected_mapping
        sources = self.sources_text
        if not all(term in sources for term in ("OpenDART", "license", "collected_at")):
            raise SubmissionVerificationError(
                "PENDING source/license/collection metadata is incomplete"
            )
        if self.allow_synthetic:
            if (
                expected.get("fixture_kind") != "controlled_synthetic"
                or expected.get("verification_status") != "test_only"
            ):
                raise SubmissionVerificationError(
                    "synthetic test bypass requires an explicit test-only expectation"
                )
            return

        if self.case_id not in _APPROVED_REAL_GOLDEN_CASE_IDS:
            raise SubmissionVerificationError(
                "PENDING case_id is not in the approved real golden inventory"
            )
        if any(
            _PLACEHOLDER_COMPANY.search(entry.corp_name)
            or _PLACEHOLDER_COMPANY.search(entry.note or "")
            for entry in self.watchlist
        ):
            raise SubmissionVerificationError(
                "PENDING watchlist contains synthetic or placeholder companies"
            )
        fixture_company_names = {
            disclosure.corp_name
            for bundle in self.bundles
            for disclosure in bundle.disclosures
        }
        if any(
            _PLACEHOLDER_COMPANY.search(corp_name)
            for corp_name in fixture_company_names
        ):
            raise SubmissionVerificationError(
                "PENDING Replay fixture contains a synthetic or placeholder company"
            )
        golden = self.golden_expectation
        if set(golden.stages) != {"T1", "T2"}:
            raise SubmissionVerificationError(
                "PENDING golden expectation must contain exactly T1 and T2"
            )
        if golden.verification.reviewer.startswith("<"):
            raise SubmissionVerificationError(
                "PENDING golden expectation reviewer is a placeholder"
            )
        if golden.verification.verified_at.utcoffset() is None:
            raise SubmissionVerificationError(
                "PENDING golden expectation verified_at must include a timezone"
            )
        if self.case_id not in sources or not all(
            submission_id in sources
            for submission_id in submission_ids
        ):
            raise SubmissionVerificationError(
                "PENDING source/license record does not identify every case submission"
            )

    def _validate_real_scope_inventory(self) -> None:
        pilot_path = self.project_root / "config" / "pilot-corrections.yaml"
        if pilot_path.is_symlink() or not pilot_path.is_file():
            raise SubmissionVerificationError(
                "PENDING config/pilot-corrections.yaml is absent"
            )
        pilot = _load_yaml_mapping(pilot_path)
        if tuple(pilot.get("correction_submission_ids", ())) != _PILOT_CORRECTION_IDS:
            raise SubmissionVerificationError(
                "PENDING pilot correction inventory is not the approved eight"
            )
        for case_id in _PILOT_CASE_IDS:
            manifest = _load_case_manifest(self.cases_root, case_id)
            if manifest.scope is not AnalysisScope.PILOT:
                raise SubmissionVerificationError(
                    f"pilot case has wrong scope: {case_id}"
                )
            correction_id = _PILOT_CASE_CORRECTIONS[case_id]
            stages = {stage.name: stage for stage in manifest.stages}
            if not {"T1", "T2"}.issubset(stages):
                raise SubmissionVerificationError(
                    f"pilot case has no T1/T2 stages: {case_id}"
                )
            t1_ids = set(stages["T1"].visible_submission_ids)
            t2_ids = set(stages["T2"].visible_submission_ids)
            if correction_id in t1_ids or t2_ids - t1_ids != {correction_id}:
                raise SubmissionVerificationError(
                    f"pilot case is not bound to its approved correction: {case_id}"
                )
            _load_golden_expectation(self.cases_root / case_id, case_id)
            _validate_case_source_inventory(
                self.sources_text,
                case_id,
                manifest,
            )
        correction_manifest = _load_case_manifest(
            self.cases_root,
            _CORRECTION_REPLAY_CASE_ID,
        )
        if correction_manifest.scope is not AnalysisScope.WATCHLIST:
            raise SubmissionVerificationError(
                "correction Replay case has wrong scope"
            )
        correction_stages = {
            stage.name: stage
            for stage in correction_manifest.stages
        }
        if set(correction_stages) != {"T1", "T2"}:
            raise SubmissionVerificationError(
                "correction Replay case requires exact T1/T2 stages"
            )
        if (
            tuple(correction_stages["T1"].visible_submission_ids)
            != _CORRECTION_REPLAY_SUBMISSION_IDS[:1]
            or tuple(correction_stages["T2"].visible_submission_ids)
            != _CORRECTION_REPLAY_SUBMISSION_IDS
        ):
            raise SubmissionVerificationError(
                "correction Replay case must expose the approved 1/5 cumulative IDs"
            )
        _load_golden_expectation(
            self.cases_root / _CORRECTION_REPLAY_CASE_ID,
            _CORRECTION_REPLAY_CASE_ID,
        )
        _validate_case_source_inventory(
            self.sources_text,
            _CORRECTION_REPLAY_CASE_ID,
            correction_manifest,
        )

    def _validate_golden_outputs(
        self,
        captures: tuple[_CapturedRun, ...],
    ) -> None:
        if len(captures) < 2:
            raise SubmissionVerificationError(
                "golden expectation requires T1 and T2 outputs"
            )
        by_stage = {
            "T1": captures[0],
            "T2": captures[1],
        }
        for stage_name, expected_stage in self.golden_expectation.stages.items():
            capture = by_stage[stage_name]
            matching = [
                result
                for result in capture.reporting_bundle.results
                if result.event_id == expected_stage.event_id
            ]
            if len(matching) != 1:
                raise SubmissionVerificationError(
                    f"golden expectation event mismatch at {stage_name}"
                )
            result = matching[0]
            if result.correction_count != expected_stage.correction_count:
                raise SubmissionVerificationError(
                    f"golden expectation correction_count mismatch at {stage_name}"
                )
            actual_signals = {
                signal.code: signal.evaluation_status
                for signal in result.signals
            }
            if any(
                actual_signals.get(code) is not expected_status
                for code, expected_status in expected_stage.signals.items()
            ):
                raise SubmissionVerificationError(
                    f"golden expectation signal mismatch at {stage_name}"
                )

            event_evidence = tuple(
                evidence
                for evidence in capture.reporting_bundle.evidence
                if evidence.event_id == result.event_id
            )
            actual_claims = {evidence.claim_code for evidence in event_evidence}
            if not set(expected_stage.expected_evidence_claims).issubset(
                actual_claims
            ):
                raise SubmissionVerificationError(
                    f"golden expectation evidence claim mismatch at {stage_name}"
                )
            if set(expected_stage.expected_warnings) != set(result.warning_codes):
                raise SubmissionVerificationError(
                    f"golden expectation warning mismatch at {stage_name}"
                )
            expected_change_fields = {
                change.field for change in expected_stage.material_changes
            }
            actual_change_fields = {
                evidence.field_or_account
                for evidence in event_evidence
                if evidence.claim_code == "F5_DIFF"
                and evidence.field_or_account is not None
            }
            if (
                stage_name == "T2"
                and actual_change_fields != expected_change_fields
            ):
                raise SubmissionVerificationError(
                    f"golden expectation material change set mismatch at {stage_name}"
                )
            for change in expected_stage.material_changes:
                _validate_golden_change(
                    capture,
                    result.event_id,
                    change,
                    stage_name=stage_name,
                )
            portfolio = next(
                (
                    analysis
                    for analysis in capture.reporting_bundle.portfolio_analyses
                    if analysis.scope is result.scope
                ),
                None,
            )
            if portfolio is None:
                raise SubmissionVerificationError(
                    f"golden expectation has no portfolio at {stage_name}"
                )
            actual_dimensions = {
                metric.dimension
                for metric in portfolio.metrics
                if metric.dimension is not None and (metric.count or 0) > 0
            }
            if actual_dimensions != set(
                expected_stage.expected_changed_dimensions
            ):
                raise SubmissionVerificationError(
                    f"golden expectation dimension mismatch at {stage_name}"
                )
            metrics = {
                metric.metric_code: metric.count
                for metric in portfolio.metrics
                if metric.dimension is None
            }
            if any(
                metrics.get(code) != count
                for code, count in expected_stage.portfolio_counts.items()
            ):
                raise SubmissionVerificationError(
                    f"golden expectation portfolio count mismatch at {stage_name}"
                )

    def _execute_acceptance(self) -> _Acceptance:
        self._validate_runtime_destinations()
        bundles_by_stage = {bundle.stage.name: bundle for bundle in self.bundles}
        if "T1" not in bundles_by_stage or "T2" not in bundles_by_stage:
            raise SubmissionVerificationError("fixture has no T1/T2 acceptance stages")
        fixture_before = _tree_hashes(self.case_root)

        with tempfile.TemporaryDirectory(prefix="signaldart-verify-") as raw_temp:
            temp_root = Path(raw_temp)
            config_path = temp_root / "config" / "config.yaml"
            config_path.parent.mkdir(parents=True)
            watchlist_target = temp_root / "config" / "watchlist.csv"
            shutil.copyfile(self.watchlist_path, watchlist_target)
            config_payload = _load_yaml_mapping(self.config_path)
            config_payload["document_ai"] = {
                **config_payload["document_ai"],
                "mode": "fake",
            }
            config_payload["solar"] = {
                **config_payload["solar"],
                "mode": "fake",
            }
            config_payload["monitoring"] = {
                **config_payload["monitoring"],
                "watchlist_path": "config/watchlist.csv",
            }
            config_payload["replay"] = {
                **config_payload["replay"],
                "cases_root": str(self.cases_root),
                "state_root": "state/replay",
            }
            config_payload["outputs"] = {
                **config_payload["outputs"],
                "root_dir": "outputs",
            }
            config_path.write_text(
                yaml.safe_dump(
                    config_payload,
                    sort_keys=False,
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            mapping_source = self.project_root / "references" / "account-mapping.yaml"
            if mapping_source.is_symlink() or not mapping_source.is_file():
                raise SubmissionVerificationError(
                    "references/account-mapping.yaml is absent or unsafe"
                )
            mapping_target = temp_root / "references" / "account-mapping.yaml"
            mapping_target.parent.mkdir(parents=True)
            shutil.copyfile(mapping_source, mapping_target)

            from scripts.run_agent import build_dependencies

            reporter = _CapturingReporter()
            dependencies = build_dependencies(config_path)
            if (
                getattr(dependencies.document_extractor, "network_capable", True)
                or getattr(dependencies.narrative_generator, "network_capable", True)
            ):
                raise SubmissionVerificationError(
                    "acceptance adapters are not provably offline"
                )
            dependencies = RunnerDependencies.model_validate(
                {
                    **dependencies.model_dump(mode="python"),
                    "reporter": reporter,
                }
            )
            states: list[ReplayState] = []
            registries: list[EventRegistry] = []
            run_logs: list[RunLog] = []
            capture_index = 0
            captures: list[_CapturedRun] = []
            requests = (
                ReplayRunRequest(
                    config_path=str(config_path),
                    case_id=self.case_id,
                    stage="T1",
                    reset_state=True,
                ),
                ReplayRunRequest(
                    config_path=str(config_path),
                    case_id=self.case_id,
                    stage="T2",
                ),
                ReplayRunRequest(
                    config_path=str(config_path),
                    case_id=self.case_id,
                    stage="T2",
                ),
            )
            for request in requests:
                run_log = run_replay(request, dependencies)
                run_logs.append(run_log)
                if len(reporter.captures) != capture_index + 1:
                    raise SubmissionVerificationError(
                        "reporter did not capture exactly one bundle"
                    )
                reporting_bundle, manifest, files = reporter.captures[capture_index]
                capture_index += 1
                replay_bundle = bundles_by_stage[request.stage]
                captures.append(
                    _CapturedRun(
                        replay_bundle=replay_bundle,
                        reporting_bundle=reporting_bundle,
                        manifest=manifest,
                        run_log=run_log,
                        files=files,
                        reopened_validated=True,
                    )
                )
                state, registry = dependencies.state_store.load(self.case_id)
                states.append(state)
                registries.append(registry)

            manifest_hash = _model_hash(
                bundles_by_stage["T2"].manifest.model_dump(mode="json")
            )

        fixture_after = _tree_hashes(self.case_root)
        if fixture_before != fixture_after:
            raise SubmissionVerificationError(
                "offline acceptance mutated Replay fixture bytes"
            )
        return _Acceptance(
            runs=tuple(captures),
            states=tuple(states),
            registries=tuple(registries),
            fixture_hashes_before=fixture_before,
            fixture_hashes_after=fixture_after,
            manifest_hash=manifest_hash,
        )

    def _validate_runtime_destinations(self) -> None:
        output_root = _submission_path(
            self.settings.outputs.root_dir,
            self.project_root,
            label="output",
        )
        state_root = _submission_path(
            self.settings.replay.state_root,
            self.project_root,
            label="Replay state",
        )
        if output_root != self.project_root / "outputs":
            raise SubmissionVerificationError(
                "outputs.root_dir must resolve to the documented outputs directory"
            )
        if state_root != self.project_root / "state" / "replay":
            raise SubmissionVerificationError(
                "replay.state_root must resolve to the documented state/replay directory"
            )


def verify_submission(
    project_root: str | Path,
    case_id: str,
) -> tuple[CheckResult, ...]:
    """Run every frozen check without mutating project state or using network."""

    return _verify_submission(
        project_root,
        case_id,
        allow_synthetic=False,
    )


def _verify_controlled_synthetic_submission(
    project_root: str | Path,
    case_id: str,
) -> tuple[CheckResult, ...]:
    """Exercise the verifier with an explicitly marked test-only package."""

    return _verify_submission(
        project_root,
        case_id,
        allow_synthetic=True,
    )


def _verify_submission(
    project_root: str | Path,
    case_id: str,
    *,
    allow_synthetic: bool,
) -> tuple[CheckResult, ...]:
    case_error = _safe_case_id_error(case_id)
    if case_error is not None:
        return tuple(
            CheckResult(name=name, passed=False, detail=case_error)
            for name in CHECKS
        )
    verifier = _Verifier(
        Path(project_root),
        case_id,
        allow_synthetic=allow_synthetic,
    )
    methods: dict[str, Callable[[], str]] = {
        name: getattr(verifier, f"check_{name}")
        for name in CHECKS
    }
    results: list[CheckResult] = []
    for name in CHECKS:
        try:
            detail = methods[name]()
        except Exception as exc:
            results.append(
                CheckResult(
                    name=name,
                    passed=False,
                    detail=_short_error(exc),
                )
            )
        else:
            results.append(CheckResult(name=name, passed=True, detail=detail))
    return tuple(results)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify one SignalDART Replay submission case offline"
    )
    parser.add_argument("--case-id", required=True)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    project_root: str | Path | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    root = Path.cwd() if project_root is None else Path(project_root)
    results = verify_submission(
        root,
        args.case_id,
    )
    for result in results:
        print(result.line())
    return 0 if all(result.passed for result in results) else 1


def _safe_case_id_error(case_id: object) -> str | None:
    if (
        not isinstance(case_id, str)
        or _CASE_ID.fullmatch(case_id) is None
        or case_id.endswith((".", " "))
        or case_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        return "safe case_id must be one cross-platform path segment"
    return None


def _submission_path(
    raw: str,
    project_root: Path,
    *,
    label: str,
) -> Path:
    candidate = Path(raw)
    configured = candidate if candidate.is_absolute() else project_root / candidate
    resolved = configured.resolve(strict=False)
    try:
        resolved.relative_to(project_root)
    except ValueError as exc:
        raise SubmissionVerificationError(
            f"{label} path is outside project root"
        ) from exc
    return resolved


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        payload = yaml.load(
            path.read_text(encoding="utf-8"),
            Loader=_UniqueKeyLoader,
        )
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise SubmissionVerificationError(
            f"could not load {path.name}: {_short_error(exc)}"
        ) from exc
    if not isinstance(payload, dict):
        raise SubmissionVerificationError(f"{path.name} must contain a mapping")
    return payload


def _load_case_manifest(cases_root: Path, case_id: str) -> ReplayManifest:
    if _safe_case_id_error(case_id) is not None:
        raise SubmissionVerificationError("scope inventory has an unsafe case_id")
    case_root = (cases_root / case_id).resolve(strict=False)
    if case_root.parent != cases_root or not case_root.is_dir():
        raise SubmissionVerificationError(f"PENDING Replay case is absent: {case_id}")
    path = case_root / "manifest.yaml"
    if path.is_symlink() or not path.is_file():
        raise SubmissionVerificationError(f"manifest is absent: {case_id}")
    try:
        manifest = ReplayManifest.model_validate(
            _normalize_manifest_payload(_load_yaml_mapping(path))
        )
    except ValidationError as exc:
        raise SubmissionVerificationError(
            f"invalid scope manifest: {case_id}"
        ) from exc
    if manifest.case_id != case_id:
        raise SubmissionVerificationError(f"scope manifest case mismatch: {case_id}")
    try:
        verify_manifest_checksums(case_root, manifest.files)
    except Exception as exc:
        raise SubmissionVerificationError(
            f"scope manifest checksum validation failed: {case_id}: "
            f"{_short_error(exc)}"
        ) from exc
    return manifest


def _load_golden_expectation(
    case_root: Path,
    case_id: str,
) -> _GoldenExpectation:
    path = case_root / "expected.yaml"
    if path.is_symlink() or not path.is_file():
        raise SubmissionVerificationError(
            f"PENDING golden expectation is absent: {case_id}"
        )
    try:
        expected = _GoldenExpectation.model_validate(_load_yaml_mapping(path))
    except ValidationError as exc:
        raise SubmissionVerificationError(
            f"PENDING golden expectation is invalid: {case_id}: "
            f"{_short_error(exc)}"
        ) from exc
    if expected.case_id != case_id:
        raise SubmissionVerificationError(
            f"PENDING golden expectation case mismatch: {case_id}"
        )
    if set(expected.stages) != {"T1", "T2"}:
        raise SubmissionVerificationError(
            f"PENDING golden expectation requires exact T1/T2 stages: {case_id}"
        )
    t1 = expected.stages["T1"]
    t2 = expected.stages["T2"]
    if t1.event_id != t2.event_id:
        raise SubmissionVerificationError(
            f"PENDING golden expectation splits one event across T1/T2: {case_id}"
        )
    if t1.material_changes:
        raise SubmissionVerificationError(
            f"PENDING T1 golden expectation has correction changes: {case_id}"
        )
    if case_id == _CORRECTION_REPLAY_CASE_ID and (
        t1.correction_count != 0
        or t2.correction_count != len(_CORRECTION_REPLAY_SUBMISSION_IDS) - 1
    ):
        raise SubmissionVerificationError(
            "PENDING golden expectation requires correction counts 0 and 4: "
            f"{case_id}"
        )
    if case_id in _PILOT_CASE_IDS and not t2.material_changes:
        raise SubmissionVerificationError(
            f"PENDING T2 golden expectation has no verified material change: {case_id}"
        )
    return expected


def _validate_case_source_inventory(
    sources: str,
    case_id: str,
    manifest: ReplayManifest,
) -> None:
    submission_ids = {
        submission_id
        for stage in manifest.stages
        for submission_id in stage.visible_submission_ids
    }
    if case_id not in sources or not all(
        submission_id in sources
        for submission_id in submission_ids
    ):
        raise SubmissionVerificationError(
            f"PENDING source/license record is incomplete: {case_id}"
        )


def _tree_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink():
            raise SubmissionVerificationError(
                "Replay fixture contains a symlink"
            )
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _normalize_manifest_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    raw_scope = normalized.get("scope")
    if isinstance(raw_scope, str):
        try:
            normalized["scope"] = AnalysisScope(raw_scope)
        except ValueError:
            pass
    raw_stages = normalized.get("stages")
    if isinstance(raw_stages, list):
        stages: list[Any] = []
        for raw_stage in raw_stages:
            if not isinstance(raw_stage, dict):
                stages.append(raw_stage)
                continue
            stage = dict(raw_stage)
            raw_datetime = stage.get("as_of_datetime")
            if isinstance(raw_datetime, str):
                try:
                    stage["as_of_datetime"] = datetime.fromisoformat(raw_datetime)
                except ValueError:
                    pass
            stages.append(stage)
        normalized["stages"] = stages
    return normalized


def _model_hash(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _csv_rows(payload: bytes) -> list[dict[str, str]]:
    try:
        text = payload.decode("utf-8")
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise SubmissionVerificationError("CSV has no header")
        return list(reader)
    except (UnicodeError, csv.Error) as exc:
        raise SubmissionVerificationError("output CSV is invalid UTF-8/CSV") from exc


def _csv_data_rows(payload: bytes) -> list[dict[str, str]]:
    return _csv_rows(payload)


def _logical_csv_rows(payload: bytes) -> tuple[tuple[tuple[str, str], ...], ...]:
    rows = (
        tuple(
            (name, value)
            for name, value in row.items()
            if name != "run_id"
        )
        for row in _csv_data_rows(payload)
    )
    return tuple(sorted(rows))


def _validate_correction_event_continuity(
    acceptance: _Acceptance,
) -> None:
    first, second, rerun = acceptance.runs
    if any(
        len(capture.reporting_bundle.results) != 1
        for capture in (first, second, rerun)
    ):
        raise SubmissionVerificationError(
            "correction acceptance must contain one result per stage"
        )
    t1_result = first.reporting_bundle.results[0]
    t2_result = second.reporting_bundle.results[0]
    rerun_result = rerun.reporting_bundle.results[0]
    if len({t1_result.event_id, t2_result.event_id, rerun_result.event_id}) != 1:
        raise SubmissionVerificationError(
            "T1, T2 correction, and rerun must retain the same event_id"
        )
    t1_ids = set(first.replay_bundle.stage.visible_submission_ids)
    t2_ids = set(second.replay_bundle.stage.visible_submission_ids)
    added_ids = t2_ids - t1_ids
    if (
        not added_ids
        or t1_result.latest_submission_id not in t1_ids
        or t2_result.latest_submission_id not in added_ids
        or rerun_result.latest_submission_id != t2_result.latest_submission_id
    ):
        raise SubmissionVerificationError(
            "T2 result is not bound to a newly visible correction"
        )
    if (
        t2_result.correction_count
        != t1_result.correction_count + len(added_ids)
        or rerun_result.correction_count != t2_result.correction_count
    ):
        raise SubmissionVerificationError(
            "T2 correction count does not match newly visible corrections"
        )
    t1_registry, t2_registry, rerun_registry = acceptance.registries
    matching_t1 = [
        event for event in t1_registry.events if event.event_id == t1_result.event_id
    ]
    matching_t2 = [
        event for event in t2_registry.events if event.event_id == t2_result.event_id
    ]
    matching_rerun = [
        event
        for event in rerun_registry.events
        if event.event_id == rerun_result.event_id
    ]
    if not (
        len(matching_t1) == len(matching_t2) == len(matching_rerun) == 1
        and set(matching_t1[0].submission_ids) == t1_ids
        and set(matching_t2[0].submission_ids) == t2_ids
        and matching_rerun[0] == matching_t2[0]
    ):
        raise SubmissionVerificationError(
            "registry did not attach the T2 correction to the T1 event"
        )


def _validate_golden_change(
    capture: _CapturedRun,
    event_id: str,
    expected: _GoldenChange,
    *,
    stage_name: str,
) -> None:
    evidence = [
        record
        for record in capture.reporting_bundle.evidence
        if record.event_id == event_id
    ]
    before_found, actual_before = _golden_claim_value(
        evidence,
        "F5_BEFORE",
        expected.field,
    )
    after_found, actual_after = _golden_claim_value(
        evidence,
        "F5_AFTER",
        expected.field,
    )
    diffs = [
        record
        for record in evidence
        if record.claim_code == "F5_DIFF"
        and record.field_or_account == expected.field
    ]
    if not before_found or not after_found or len(diffs) != 1:
        raise SubmissionVerificationError(
            f"golden expectation material change is unresolved at {stage_name}: "
            f"{expected.field}"
        )
    if (
        actual_before != _golden_scalar(expected.before)
        or actual_after != _golden_scalar(expected.after)
    ):
        raise SubmissionVerificationError(
            f"golden expectation before/after mismatch at {stage_name}: "
            f"{expected.field}"
        )
    if expected.direction is not None and expected.direction != _change_direction(
        actual_before,
        actual_after,
    ):
        raise SubmissionVerificationError(
            f"golden expectation direction mismatch at {stage_name}: "
            f"{expected.field}"
        )
    diff_result = diffs[0].result
    if not isinstance(diff_result, dict):
        raise SubmissionVerificationError(
            f"golden expectation diff result is absent at {stage_name}: "
            f"{expected.field}"
        )
    for expected_name, result_name in (
        ("delta_days", "delta_days"),
        ("absolute_change_krw", "absolute_change_krw"),
        ("relative_change_pct", "relative_change_pct"),
        ("material", "material"),
    ):
        if expected_name not in expected.model_fields_set:
            continue
        if _golden_scalar(diff_result.get(result_name)) != _golden_scalar(
            getattr(expected, expected_name)
        ):
            raise SubmissionVerificationError(
                f"golden expectation {expected_name} mismatch at "
                f"{stage_name}: {expected.field}"
            )


def _golden_claim_value(
    evidence: Sequence[Any],
    claim_prefix: str,
    field: str,
) -> tuple[bool, Any]:
    direct = [
        record
        for record in evidence
        if record.claim_code == f"{claim_prefix}:{field}"
    ]
    if len(direct) == 1:
        return True, _golden_scalar(direct[0].normalized_value)
    if direct:
        return False, None

    parts = field.split(".")
    for split_at in range(len(parts) - 1, 0, -1):
        parent_field = ".".join(parts[:split_at])
        parent = [
            record
            for record in evidence
            if record.claim_code == f"{claim_prefix}:{parent_field}"
        ]
        if len(parent) != 1:
            continue
        value = _golden_scalar(parent[0].normalized_value)
        try:
            for child in parts[split_at:]:
                value = value[child]
        except (KeyError, TypeError):
            continue
        return True, value
    return False, None


def _golden_scalar(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {
            str(name): _golden_scalar(item)
            for name, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return tuple(_golden_scalar(item) for item in value)
    return value


def _change_direction(before: Any, after: Any) -> str:
    if before is None:
        return "appeared"
    if after is None:
        return "disappeared"
    try:
        before_date = date.fromisoformat(before) if isinstance(before, str) else None
        after_date = date.fromisoformat(after) if isinstance(after, str) else None
    except ValueError:
        before_date = None
        after_date = None
    if before_date is not None and after_date is not None:
        return "delayed" if after_date > before_date else "advanced"
    if (
        isinstance(before, (int, float, Decimal))
        and not isinstance(before, bool)
        and isinstance(after, (int, float, Decimal))
        and not isinstance(after, bool)
    ):
        return "increase" if after > before else "decrease"
    return "changed"


def _validate_capture_files(capture: _CapturedRun) -> None:
    for name, payload in capture.files.items():
        try:
            payload.decode("utf-8")
        except UnicodeError as exc:
            raise SubmissionVerificationError(
                f"{name} is not UTF-8"
            ) from exc
    expected_headers = {
        "portfolio_summary.csv": PORTFOLIO_HEADERS,
        "signals.csv": SIGNAL_HEADERS,
        "evidence.csv": EVIDENCE_HEADERS,
    }
    for name, expected in expected_headers.items():
        reader = csv.reader(io.StringIO(capture.files[name].decode("utf-8")))
        try:
            actual = tuple(next(reader))
        except (StopIteration, csv.Error) as exc:
            raise SubmissionVerificationError(f"{name} has no valid header") from exc
        if actual != expected:
            raise SubmissionVerificationError(f"{name} header drifted")
    run_log = json.loads(capture.files["run_log.json"])
    if (
        run_log.get("mode") != "replay"
        or run_log.get("case_id") != capture.run_log.case_id
        or run_log.get("stage") != capture.run_log.stage
    ):
        raise SubmissionVerificationError("run_log identity does not match execution")
    daily = capture.files["daily_review.md"].decode("utf-8")
    if daily.count(DISCLAIMER) != 1:
        raise SubmissionVerificationError("daily_review disclaimer is not exact")
    analysis = capture.files["analysis_findings.md"].decode("utf-8")
    headings = tuple(
        line.removeprefix("## ").strip()
        for line in analysis.splitlines()
        if line.startswith("## ")
    )
    if headings != ANALYSIS_HEADINGS:
        raise SubmissionVerificationError("analysis_findings headings drifted")


def _scan_secrets(project_root: Path) -> tuple[str, ...]:
    findings: set[str] = set()
    for directory, names, files in os.walk(project_root, followlinks=False):
        base = Path(directory)
        safe_directories: list[str] = []
        for name in sorted(names):
            path = base / name
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                findings.add(path.relative_to(project_root).as_posix())
                continue
            relative_directory = path.relative_to(project_root).as_posix()
            if (
                name not in _SKIP_SECRET_DIRECTORIES
                and relative_directory not in _SKIP_SECRET_RELATIVE_DIRECTORIES
            ):
                safe_directories.append(name)
        names[:] = safe_directories
        for filename in sorted(files):
            path = base / filename
            relative = path.relative_to(project_root).as_posix()
            if path.is_symlink():
                findings.add(relative)
                continue
            if filename != ".env.example" and (
                filename == ".env" or filename.startswith(".env.")
            ):
                findings.add(relative)
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                findings.add(relative)
                continue
            if b"\0" in raw:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeError:
                continue
            if filename == ".env.example":
                invalid = [
                    line
                    for line in text.splitlines()
                    if line.strip()
                    and not line.lstrip().startswith("#")
                    and re.fullmatch(r"[A-Z][A-Z0-9_]*=?", line.strip()) is None
                ]
                if invalid:
                    findings.add(relative)
                continue
            if _COMMON_SECRET.search(text) or _BEARER_SECRET.search(text):
                findings.add(relative)
                continue
            if any(
                not _is_placeholder(match.group(1))
                for match in _QUERY_SECRET.finditer(text)
            ):
                findings.add(relative)
    return tuple(sorted(findings))


def _is_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    return (
        normalized in {"", "...", "redacted", "example", "changeme"}
        or normalized.startswith("<")
        or normalized.startswith("${")
        or (normalized.startswith("{") and normalized.endswith("}"))
    )


def _contains_positive_capability_claim(text: str) -> bool:
    return any(
        pattern.search(text) is not None
        for pattern in _POSITIVE_CAPABILITY_CLAIMS
    )


def _short_error(error: BaseException) -> str:
    detail = " ".join(str(error).split())
    return detail or error.__class__.__name__


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "CHECKS",
    "CheckResult",
    "build_parser",
    "main",
    "verify_submission",
]
