from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from jsonschema import validate as validate_json_schema

import signaldart.reporting as reporting
from signaldart.output_contracts import (
    EVIDENCE_HEADERS,
    OUTPUT_FILENAMES,
    PORTFOLIO_HEADERS,
    SIGNAL_HEADERS,
    OutputExistsError,
    OutputValidationError,
)
from signaldart.reporting import validate_outputs, write_outputs
from signaldart.schemas import NarrativeResult, RunLog, SolarResponse
from tests.test_output_contracts import RUN_ID, eid, reporting_bundle_factory


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUN_LOG_SCHEMA = PROJECT_ROOT / "assets" / "run-log-schema.json"


def read_header(path: Path) -> tuple[str, ...]:
    with path.open("r", encoding="utf-8", newline="") as stream:
        return tuple(next(csv.reader(stream)))


def staging_paths(output_root: Path) -> list[Path]:
    return list(output_root.glob(f".{RUN_ID}-*")) if output_root.exists() else []


def reservation_path(output_root: Path) -> Path:
    return output_root / f".{RUN_ID}.publish.lock"


def bundle_with_narratives(count: int):
    bundle = reporting_bundle_factory()
    narratives = [
        NarrativeResult(
            response=SolarResponse(
                headline=f"검토 보조 설명 {index}",
                what_changed=["확인된 비율은 15.0%입니다."],
                why_review=[],
                next_checks=[],
                limitations=[],
                evidence_ids=[eid("EV-F2-RATIO")],
            ),
            rendered_text="확인된 비율은 15.0%입니다.",
            source="deterministic_template",
            fallback_used=True,
            llm_fallback_count_increment=1,
        )
        for index in range(1, count + 1)
    ]
    return bundle.model_copy(
        update={
            "narratives": narratives,
            "run_log": bundle.run_log.model_copy(
                update={"llm_fallback_count": count}
            ),
        }
    )


def test_output_bundle_contains_exact_six_immediate_regular_files(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "outputs"

    manifest = write_outputs(reporting_bundle_factory(), output_root)

    final = output_root / RUN_ID
    assert Path(manifest.root) == final.resolve()
    assert tuple(manifest.files) == OUTPUT_FILENAMES
    assert {path.name for path in final.iterdir()} == set(OUTPUT_FILENAMES)
    assert all(path.is_file() and not path.is_symlink() for path in final.iterdir())
    assert staging_paths(output_root) == []


@pytest.mark.parametrize("narrative_count", [1, 2])
def test_narrative_ordinals_are_traced_through_reopen_and_atomic_promotion(
    tmp_path: Path,
    narrative_count: int,
) -> None:
    output_root = tmp_path / "outputs"
    bundle = bundle_with_narratives(narrative_count)

    manifest = write_outputs(bundle, output_root)

    daily = manifest.path("daily_review.md").read_text(encoding="utf-8")
    assert all(
        f"보조 설명 {index}:" in daily
        for index in range(1, narrative_count + 1)
    )
    validate_outputs(manifest, bundle)
    assert Path(manifest.root).is_dir()
    assert staging_paths(output_root) == []


def test_injected_unregistered_narrative_ordinal_blocks_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "outputs"
    original = reporting._render_daily_review

    def inject_unregistered_ordinal(*args, **kwargs):
        rendered = original(*args, **kwargs)
        return reporting.RenderedDocument(
            text=rendered.text.replace("보조 설명 2:", "보조 설명 3:"),
            ledger=rendered.ledger,
            template_name=rendered.template_name,
        )

    monkeypatch.setattr(reporting, "_render_daily_review", inject_unregistered_ordinal)

    with pytest.raises(OutputValidationError, match="3"):
        write_outputs(bundle_with_narratives(2), output_root)

    assert not (output_root / RUN_ID).exists()
    assert staging_paths(output_root) == []


@pytest.mark.parametrize(
    ("index", "total"),
    [
        (True, 1),
        (1, True),
        (1.0, 1),
        (1, 1.0),
        (0, 1),
        (2, 1),
        (1, 0),
    ],
)
def test_narrative_ordinal_requires_a_valid_integer_sequence_position(
    index: object,
    total: object,
) -> None:
    with pytest.raises(OutputValidationError, match="ordinal"):
        reporting.ClaimLedger().ordinal(index, total)


def test_csv_headers_preserve_exact_original_contract_and_additions(
    tmp_path: Path,
) -> None:
    manifest = write_outputs(reporting_bundle_factory(), tmp_path / "outputs")

    assert read_header(manifest.path("portfolio_summary.csv")) == PORTFOLIO_HEADERS
    assert read_header(manifest.path("signals.csv")) == SIGNAL_HEADERS
    assert read_header(manifest.path("evidence.csv")) == EVIDENCE_HEADERS


def test_manifest_hashes_cover_reopened_file_bytes(tmp_path: Path) -> None:
    manifest = write_outputs(reporting_bundle_factory(), tmp_path / "outputs")

    assert set(manifest.sha256_by_name) == set(OUTPUT_FILENAMES)
    for name in OUTPUT_FILENAMES:
        assert hashlib.sha256(manifest.path(name).read_bytes()).hexdigest() == (
            manifest.sha256_by_name[name]
        )


def test_portfolio_csv_hash_is_stable_for_permuted_metric_inputs(
    tmp_path: Path,
) -> None:
    original = reporting_bundle_factory()
    analysis = original.portfolio_analyses[0]
    permuted = original.model_copy(
        update={
            "portfolio_analyses": [
                analysis.model_copy(
                    update={"metrics": list(reversed(analysis.metrics))}
                )
            ]
        }
    )

    first = write_outputs(original, tmp_path / "first")
    second = write_outputs(permuted, tmp_path / "second")

    assert first.sha256_by_name["portfolio_summary.csv"] == (
        second.sha256_by_name["portfolio_summary.csv"]
    )


def test_run_log_uses_final_path_and_passes_closed_json_schema(
    tmp_path: Path,
) -> None:
    manifest = write_outputs(reporting_bundle_factory(), tmp_path / "outputs")
    payload = json.loads(manifest.path("run_log.json").read_text(encoding="utf-8"))
    schema = json.loads(RUN_LOG_SCHEMA.read_text(encoding="utf-8"))

    validate_json_schema(payload, schema)
    assert payload["output_path"] == str(Path(manifest.root))
    assert payload["mode"] == "replay"
    assert payload["case_id"] == "correction-demo"
    assert payload["stage"] == "T2"
    assert payload["document_ai_fallback_count"] == 1
    assert set(payload) == set(RunLog.model_fields)


def test_existing_final_directory_is_never_overwritten_or_deleted(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "outputs"
    final = output_root / RUN_ID
    final.mkdir(parents=True)
    sentinel = final / "keep-me.txt"
    sentinel.write_text("original", encoding="utf-8")

    with pytest.raises(OutputExistsError):
        write_outputs(reporting_bundle_factory(), output_root)

    assert sentinel.read_text(encoding="utf-8") == "original"
    assert {path.name for path in final.iterdir()} == {"keep-me.txt"}
    assert staging_paths(output_root) == []


def test_dangling_final_symlink_is_never_replaced(tmp_path: Path) -> None:
    output_root = tmp_path / "outputs"
    output_root.mkdir()
    final = output_root / RUN_ID
    try:
        final.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")

    with pytest.raises(OutputExistsError):
        write_outputs(reporting_bundle_factory(), output_root)

    assert os.path.lexists(final)
    assert final.is_symlink()
    assert staging_paths(output_root) == []
    assert not reservation_path(output_root).exists()


def test_publish_reservation_makes_first_writer_win_without_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "outputs"
    first_entered = threading.Event()
    release_first = threading.Event()
    original = reporting._render_all
    call_lock = threading.Lock()
    call_count = 0

    def block_first(bundle):
        nonlocal call_count
        with call_lock:
            call_count += 1
            position = call_count
        if position == 1:
            first_entered.set()
            assert release_first.wait(timeout=10)
        return original(bundle)

    monkeypatch.setattr(reporting, "_render_all", block_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(
            write_outputs,
            reporting_bundle_factory(),
            output_root,
        )
        assert first_entered.wait(timeout=10)
        try:
            with pytest.raises(OutputExistsError):
                write_outputs(reporting_bundle_factory(), output_root)
        finally:
            release_first.set()
        manifest = first.result(timeout=10)

    assert Path(manifest.root) == output_root.resolve() / RUN_ID
    assert call_count == 1
    assert not reservation_path(output_root).exists()
    assert staging_paths(output_root) == []


@pytest.mark.parametrize("fault_after_file", range(1, 6))
def test_each_mid_render_fault_leaves_no_final_or_staging_directory(
    tmp_path: Path,
    fault_after_file: int,
) -> None:
    output_root = tmp_path / "outputs"

    with pytest.raises(OutputValidationError, match="injected"):
        write_outputs(
            reporting_bundle_factory(),
            output_root,
            _fault_after_file=fault_after_file,
        )

    assert not (output_root / RUN_ID).exists()
    assert staging_paths(output_root) == []
    assert not reservation_path(output_root).exists()


def test_untraceable_number_rejects_bundle_without_partial_publication(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "outputs"
    bundle = reporting_bundle_factory(
        extra_sentence="근거 없는 비율은 77.7%입니다."
    )

    with pytest.raises(OutputValidationError, match="77.7"):
        write_outputs(bundle, output_root)

    assert not (output_root / RUN_ID).exists()
    assert staging_paths(output_root) == []


@pytest.mark.parametrize(
    "unsupported_claim",
    (".15%", "15e10%", "0x0F%", "１５．９９９％"),
)
def test_alternate_unsupported_numeric_claim_never_reaches_promotion(
    tmp_path: Path,
    unsupported_claim: str,
) -> None:
    output_root = tmp_path / "outputs"
    bundle = reporting_bundle_factory(
        extra_sentence=f"근거와 다른 비율은 {unsupported_claim}입니다."
    )

    with pytest.raises(OutputValidationError, match="dynamic value"):
        write_outputs(bundle, output_root)

    assert not (output_root / RUN_ID).exists()
    assert staging_paths(output_root) == []


@pytest.mark.parametrize(
    "unsafe_run_id",
    (
        "../escape",
        "nested/run",
        r"nested\\run",
        ".",
        "..",
        ".hidden",
        "CON",
        "run:bad",
        "run\nname",
        "run\tname",
        "run\x01name",
        "run name",
        "실행-1",
        "run\u200bname",
        "r" * 129,
    ),
)
def test_unsafe_run_id_is_rejected_before_path_composition(
    tmp_path: Path,
    unsafe_run_id: str,
) -> None:
    bundle = reporting_bundle_factory()
    bundle = bundle.model_copy(
        update={
            "run_context": bundle.run_context.model_copy(
                update={"run_id": unsafe_run_id}
            ),
            "run_log": bundle.run_log.model_copy(update={"run_id": unsafe_run_id}),
            "portfolio_analyses": [
                analysis.model_copy(
                    update={
                        "run_id": unsafe_run_id,
                        "metrics": [
                            metric.model_copy(update={"run_id": unsafe_run_id})
                            for metric in analysis.metrics
                        ],
                    }
                )
                for analysis in bundle.portfolio_analyses
            ],
            "evidence": [
                record.model_copy(update={"run_id": unsafe_run_id})
                for record in bundle.evidence
            ],
        }
    )

    with pytest.raises(OutputValidationError, match="run_id"):
        write_outputs(bundle, tmp_path / "outputs")

    assert not (tmp_path / "escape").exists()


def test_staging_creation_os_error_is_wrapped_and_releases_reservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "outputs"

    def fail_mkdtemp(*args, **kwargs):
        raise OSError("injected staging failure")

    monkeypatch.setattr(reporting.tempfile, "mkdtemp", fail_mkdtemp)

    with pytest.raises(OutputValidationError, match="staging"):
        write_outputs(reporting_bundle_factory(), output_root)

    assert not (output_root / RUN_ID).exists()
    assert not reservation_path(output_root).exists()


def test_reopen_validation_detects_tampering_without_deleting_final(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "outputs"
    bundle = reporting_bundle_factory()
    manifest = write_outputs(bundle, output_root)
    signals = manifest.path("signals.csv")
    signals.write_text("bad,header\n", encoding="utf-8")

    with pytest.raises(OutputValidationError):
        validate_outputs(manifest, bundle)

    assert Path(manifest.root).exists()
    assert signals.read_text(encoding="utf-8") == "bad,header\n"
