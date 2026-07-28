from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from signaldart.ai_cache import (
    ValidatedJsonCache,
    canonical_json_bytes,
    payload_sha256,
)
from signaldart.document_ai import document_cache_key
from signaldart.replay_loader import load_replay_case
from signaldart.reporting import write_outputs
from signaldart.runner import run_replay
from signaldart.schemas import (
    DocumentExtraction,
    ManifestFile,
    ReplayBundle,
    ReplayRunRequest,
    ReplayRuntimeArtifact,
    ReportingBundle,
    RunnerDependencies,
)
from signaldart.state_store import ReplayStateStore


PROJECT_ROOT = Path(__file__).parents[1]
CASE_SOURCE = PROJECT_ROOT / "tests" / "fixtures" / "replay_loader_case"
WATCHLIST_SOURCE = PROJECT_ROOT / "tests" / "fixtures" / "watchlist_valid.csv"


class FrozenClock:
    def __call__(self) -> datetime:
        return datetime(2026, 7, 28, 3, 4, 5, tzinfo=UTC)


class NetworkForbiddenDocumentExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> Any:
        raise AssertionError("offline Replay must not call Document AI")


class NetworkForbiddenSolarGenerator:
    adapter_version = "harness-solar-pro3-v1"
    network_capable = False

    def generate(self, request: Any) -> Any:
        raise AssertionError("offline Replay must not call Solar")


class CapturingReporter:
    def __init__(self) -> None:
        self.bundles: list[ReportingBundle] = []

    def __call__(self, bundle: ReportingBundle, output_root: Path) -> Any:
        self.bundles.append(bundle)
        return write_outputs(bundle, output_root)


@dataclass(frozen=True)
class ReplayHarness:
    config_path: Path
    state_store: ReplayStateStore
    dependencies: RunnerDependencies
    output_root: Path
    reporter: CapturingReporter


def make_harness(
    tmp_path: Path,
    *,
    replay_loader: Any = load_replay_case,
    document_extractor: Any | None = None,
    reporter: Any | None = None,
    document_mode: str = "offline",
    solar_mode: str = "offline",
) -> ReplayHarness:
    output_root = tmp_path / "outputs"
    state_root = tmp_path / "state" / "replay"
    payload = yaml.safe_load((PROJECT_ROOT / "config" / "config.yaml").read_text("utf-8"))
    watchlist_path = tmp_path / "config" / "watchlist.csv"
    watchlist_path.parent.mkdir(parents=True)
    watchlist_path.write_bytes(WATCHLIST_SOURCE.read_bytes())
    payload["monitoring"]["watchlist_path"] = "config/watchlist.csv"
    payload["replay"]["cases_root"] = str(CASE_SOURCE.parent)
    payload["replay"]["state_root"] = str(state_root)
    payload["outputs"]["root_dir"] = str(output_root)
    payload["document_ai"]["mode"] = document_mode
    payload["solar"]["mode"] = solar_mode
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    capturing = reporter if reporter is not None else CapturingReporter()
    store = ReplayStateStore(state_root)
    dependencies = RunnerDependencies(
        replay_loader=replay_loader,
        state_store=store,
        document_extractor=document_extractor
        or NetworkForbiddenDocumentExtractor(),
        narrative_generator=NetworkForbiddenSolarGenerator(),
        reporter=capturing,
        clock=FrozenClock(),
    )
    return ReplayHarness(
        config_path=config_path,
        state_store=store,
        dependencies=dependencies,
        output_root=output_root,
        reporter=capturing,
    )


def request(
    harness: ReplayHarness,
    stage: str,
    *,
    reset_state: bool = False,
) -> ReplayRunRequest:
    return ReplayRunRequest(
        config_path=str(harness.config_path),
        case_id="replay_loader_case",
        stage=stage,
        reset_state=reset_state,
    )


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _loader_with_usable_financial_rows(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    artifacts = []
    updated_digests: dict[str, str] = {}
    names = {
        "유동자산": "자산총계",
        "유동부채": "부채총계",
    }
    for artifact in bundle.runtime_artifacts:
        if artifact.role != "financial_row":
            artifacts.append(artifact)
            continue
        payload = json.loads(artifact.data.decode("utf-8"))
        for row in payload["list"]:
            row["account_nm"] = names.get(row["account_nm"], row["account_nm"])
            row["currency"] = "KRW"
        data = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        updated_digests[artifact.relative_path] = digest
        artifacts.append(
            ReplayRuntimeArtifact(
                relative_path=artifact.relative_path,
                sha256=digest,
                data=data,
                role=artifact.role,
                namespace=artifact.namespace,
            )
        )
    manifest = bundle.manifest.model_copy(
        update={
            "files": tuple(
                item.model_copy(
                    update={
                        "sha256": updated_digests.get(item.path, item.sha256)
                    }
                )
                for item in bundle.manifest.files
            )
        }
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "manifest": manifest,
                "runtime_artifacts": tuple(artifacts),
            }
        ).model_dump(mode="python")
    )


DOCUMENT_BYTES = b"%PDF immutable retained correction document"
DOCUMENT_CACHE_KEY = document_cache_key(
    DOCUMENT_BYTES,
    "1.0",
    "upstage-document-parse-v1",
)
DOCUMENT_PAYLOAD = DocumentExtraction(
    submission_id="20260710000002"
).model_dump(mode="json")
DOCUMENT_SEED_BYTES = canonical_json_bytes(
    {
        "cache_key": DOCUMENT_CACHE_KEY,
        "schema_version": "1.0",
        "adapter_version": "upstage-document-parse-v2",
        "payload_sha256": payload_sha256(DOCUMENT_PAYLOAD),
        "validated_at": "2026-07-28T00:00:00+00:00",
        "payload": DOCUMENT_PAYLOAD,
    }
)


def _loader_with_document_and_seed(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    document_path = "documents/20260710000002.pdf"
    seed_path = f"ai_cache/document_ai/{DOCUMENT_CACHE_KEY}.json"
    document_digest = hashlib.sha256(DOCUMENT_BYTES).hexdigest()
    seed_digest = hashlib.sha256(DOCUMENT_SEED_BYTES).hexdigest()
    manifest = bundle.manifest.model_copy(
        update={
            "files": (
                *bundle.manifest.files,
                ManifestFile(path=document_path, sha256=document_digest),
                ManifestFile(path=seed_path, sha256=seed_digest),
            )
        }
    )
    artifacts = (
        *bundle.runtime_artifacts,
        ReplayRuntimeArtifact(
            relative_path=document_path,
            sha256=document_digest,
            data=DOCUMENT_BYTES,
            role="document",
        ),
        ReplayRuntimeArtifact(
            relative_path=seed_path,
            sha256=seed_digest,
            data=DOCUMENT_SEED_BYTES,
            role="preseeded_ai_cache",
            namespace="document_ai",
        ),
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "manifest": manifest,
                "runtime_artifacts": artifacts,
            }
        ).model_dump(mode="python")
    )


def test_real_replay_pipeline_uses_verified_artifacts_and_emits_six_outputs(
    tmp_path: Path,
) -> None:
    fixture_before = _tree_hash(CASE_SOURCE)
    harness = make_harness(tmp_path)

    run_log = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    assert run_log.run_status == "partial_success"
    assert run_log.new_submissions_found == 1
    assert run_log.events_processed == 1
    assert run_log.output_path is not None
    assert sorted(path.name for path in Path(run_log.output_path).iterdir()) == [
        "analysis_findings.md",
        "daily_review.md",
        "evidence.csv",
        "portfolio_summary.csv",
        "run_log.json",
        "signals.csv",
    ]
    assert _tree_hash(CASE_SOURCE) == fixture_before
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.last_completed_stage == "T1"
    assert state.processed_submission_ids == ["20260701000001"]
    assert len(registry.events) == 1


def test_each_target_uses_its_own_financial_cutoff_and_shared_evidence_pipeline(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_usable_financial_rows,
    )
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    run_replay(request(harness, "T2"), harness.dependencies)

    first_bundle, second_bundle = harness.reporter.bundles
    first_financial_ids = {
        record.source_submission_id
        for record in first_bundle.evidence
        if record.source_type == "dart_financial_row"
    }
    second_financial_ids = {
        record.source_submission_id
        for record in second_bundle.evidence
        if record.source_type == "dart_financial_row"
    }

    assert first_financial_ids == {"20260515000003"}
    assert second_financial_ids == {"20260705000004"}
    assert all(record.run_id == first_bundle.run_context.run_id for record in first_bundle.evidence)
    assert all(record.run_id == second_bundle.run_context.run_id for record in second_bundle.evidence)
    assert first_bundle.run_context.run_id != second_bundle.run_context.run_id
    for bundle in (first_bundle, second_bundle):
        evidence_by_id = {
            record.evidence_id: record for record in bundle.evidence
        }
        for result in bundle.results:
            assert all(
                evidence_by_id[evidence_id].event_id == result.event_id
                and evidence_by_id[evidence_id].corp_code == result.corp_code
                for evidence_id in result.evidence_ids
            )
            f1 = next(signal for signal in result.signals if signal.code == "F1")
            count_roots = [
                evidence_by_id[evidence_id]
                for evidence_id in f1.evidence_ids
                if evidence_by_id[evidence_id].claim_code == "F1_COUNT"
            ]
            assert len(count_roots) == 1
            assert count_roots[0].event_id == result.event_id
            assert any(
                evidence_by_id[parent_id].claim_code == "F1_EVENT"
                and evidence_by_id[parent_id].event_id != result.event_id
                and evidence_by_id[parent_id].corp_code == result.corp_code
                for parent_id in count_roots[0].parent_evidence_ids
            )


def test_preseeded_ai_cache_is_copied_from_retained_bytes_to_writable_state(
    tmp_path: Path,
) -> None:
    fixture_before = _tree_hash(CASE_SOURCE)
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_and_seed,
    )
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)

    second = run_replay(request(harness, "T2"), harness.dependencies)

    writable_seed = (
        tmp_path
        / "state"
        / "cache"
        / "replay"
        / "cases"
        / "replay_loader_case"
        / "ai_cache"
        / "document_ai"
        / f"{DOCUMENT_CACHE_KEY}.json"
    )
    assert second.events_processed == 1
    assert writable_seed.read_bytes() == DOCUMENT_SEED_BYTES
    assert _tree_hash(CASE_SOURCE) == fixture_before


def test_preseeded_ai_cache_uses_shortened_runtime_case_segment(
    tmp_path: Path,
) -> None:
    case_id = "pilot_amount_dual_threshold_20221206000200"
    legacy_relative = (
        Path("state/cache/replay/cases")
        / case_id
        / "ai_cache/document_ai"
        / f"{DOCUMENT_CACHE_KEY}.json"
    )
    desired_legacy_length = 262
    padding_length = (
        desired_legacy_length
        - len(os.fspath(tmp_path))
        - len(os.fspath(legacy_relative))
        - 2
    )
    if padding_length < 1:
        pytest.skip("pytest temporary root is too long for this boundary test")
    harness_root = tmp_path / ("x" * padding_length)

    def long_case_loader(
        cases_root: Path,
        requested_case_id: str,
        stage: str,
    ) -> ReplayBundle:
        assert requested_case_id == case_id
        bundle = _loader_with_document_and_seed(
            cases_root,
            "replay_loader_case",
            stage,
        )
        manifest = bundle.manifest.model_copy(
            update={"case_id": requested_case_id}
        )
        return ReplayBundle.model_validate(
            bundle.model_copy(
                update={
                    "case_id": requested_case_id,
                    "manifest": manifest,
                }
            ).model_dump(mode="python")
        )

    harness = make_harness(
        harness_root,
        replay_loader=long_case_loader,
    )
    run_replay(
        ReplayRunRequest(
            config_path=str(harness.config_path),
            case_id=case_id,
            stage="T1",
            reset_state=True,
        ),
        harness.dependencies,
    )

    cache_root = harness_root / "state" / "cache"
    shortened_seed = ValidatedJsonCache(cache_root).cache_path(
        case_id,
        "document_ai",
        DOCUMENT_CACHE_KEY,
    )
    assert case_id not in shortened_seed.parts
    assert shortened_seed.read_bytes() == DOCUMENT_SEED_BYTES
