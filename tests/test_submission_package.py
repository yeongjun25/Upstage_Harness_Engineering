from __future__ import annotations

import hashlib
import inspect
import json
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import scripts.verify_submission as verifier_module
from scripts.run_agent import main as run_agent_main
from scripts.verify_submission import (
    CHECKS,
    CheckResult,
    SubmissionVerificationError,
    _Verifier,
    _contains_positive_capability_claim,
    _scan_secrets,
    _validate_correction_event_continuity,
    _verify_controlled_synthetic_submission,
    main,
    verify_submission,
)


ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "synthetic_replay_case"
CORRECTION_REPLAY_CASE_ID = "watchlist-8-correction-replay-20260728"
CORRECTION_REPLAY_SUBMISSION_IDS = (
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
)


def _copy(relative_path: str, destination_root: Path) -> None:
    source = ROOT / relative_path
    destination = destination_root / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _build_controlled_package(root: Path) -> Path:
    for relative_path in (
        "SKILL.md",
        "AGENTS.md",
        "README.md",
        "PRD.md",
        "references/claim-boundary.md",
        "references/account-mapping.yaml",
        "outputs/sample/.gitkeep",
        "outputs/sample/harness-check.md",
        "scripts/run_agent.py",
        "scripts/collect_fixtures.py",
    ):
        _copy(relative_path, root)

    config_text = (ROOT / "config/config.yaml").read_text(encoding="utf-8")
    config_text = config_text.replace("mode: prefer_live", "mode: fake")
    config_path = root / "config/config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(config_text, encoding="utf-8")

    watchlist_rows = [
        "corp_code,corp_name,stock_code,market,test_role,active,note",
        "00126380,Synthetic One,000001,KOSPI,normal_control_a,true,controlled test",
        "00000002,Synthetic Two,000002,KOSPI,normal_control_b,true,controlled test",
        "00000003,Synthetic Three,000003,KOSPI,repeated_cb_a,true,controlled test",
        "00000004,Synthetic Four,000004,KOSPI,repeated_cb_b,true,controlled test",
        "00000005,Synthetic Five,000005,KOSPI,important_correction_schedule,true,controlled test",
        "00000006,Synthetic Six,000006,KOSPI,important_correction_amount_or_purpose,true,controlled test",
        "00000007,Synthetic Seven,000007,KOSPI,document_edge,true,controlled test",
        "00000008,Synthetic Eight,000008,KOSPI,data_edge,true,controlled test",
    ]
    (root / "config/watchlist.csv").write_text(
        "\n".join(watchlist_rows) + "\n",
        encoding="utf-8",
    )

    source_case = ROOT / "tests/fixtures/replay_loader_case"
    case_root = root / "replay/cases" / CASE_ID
    shutil.copytree(source_case, case_root)
    manifest_path = case_root / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["case_id"] = CASE_ID
    account_names = {
        "유동자산": "자산총계",
        "유동부채": "부채총계",
    }
    for relative_path in (
        "financial_rows/20260515000003-CFS.json",
        "financial_rows/20260705000004-CFS.json",
    ):
        financial_path = case_root / relative_path
        payload = json.loads(financial_path.read_text(encoding="utf-8"))
        for row in payload["list"]:
            row["account_nm"] = account_names.get(row["account_nm"], row["account_nm"])
            row["currency"] = "KRW"
        financial_bytes = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        financial_path.write_bytes(financial_bytes)
        for entry in manifest["files"]:
            if entry["path"] == relative_path:
                entry["sha256"] = hashlib.sha256(financial_bytes).hexdigest()
    manifest_path.write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (case_root / "expected.yaml").write_text(
        "fixture_kind: controlled_synthetic\n"
        "verification_status: test_only\n",
        encoding="utf-8",
    )

    sources = root / "references/sources-and-licenses.md"
    sources.write_text(
        "# Sources and licenses\n\n"
        f"- case: `{CASE_ID}`\n"
        "- source: OpenDART public disclosure API\n"
        "- URL: https://opendart.fss.or.kr/\n"
        "- license/terms: controlled synthetic test; no redistributed filing document\n"
        "- collected_at: 2026-07-28T00:00:00+09:00\n",
        encoding="utf-8",
    )
    return root


def _result_map(root: Path, *, allow_synthetic: bool = True) -> dict[str, object]:
    verifier = (
        _verify_controlled_synthetic_submission
        if allow_synthetic
        else verify_submission
    )
    return {
        result.name: result
        for result in verifier(root, CASE_ID)
    }


def _golden_stage(event_id: str, correction_count: int) -> dict[str, object]:
    return {
        "event_id": event_id,
        "correction_count": correction_count,
        "signals": {"F5": "triggered" if correction_count else "not_applicable"},
        "expected_evidence_claims": ["F5_DIFF" if correction_count else "FILING_DATE"],
        "material_changes": (
            [
                {
                    "field": "payment_date",
                    "before": "2026-05-27",
                    "after": "2026-06-29",
                    "direction": "delayed",
                    "delta_days": 33,
                    "material": True,
                }
            ]
            if correction_count
            else []
        ),
        "expected_changed_dimensions": ["schedule"] if correction_count else [],
        "expected_warnings": [],
        "portfolio_counts": {"event_count": 1},
    }


def _write_golden_expectation(
    case_root: Path,
    *,
    t1_event_id: str = "CB-00101044-20260526000523",
    t2_event_id: str = "CB-00101044-20260526000523",
    t1_correction_count: int = 0,
    t2_correction_count: int = 4,
    verification_status: str = "human_verified",
) -> None:
    case_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0",
        "case_id": CORRECTION_REPLAY_CASE_ID,
        "verification": {
            "status": verification_status,
            "reviewer": "reviewer@example.test",
            "verified_at": "2026-07-28T12:00:00+09:00",
        },
        "stages": {
            "T1": _golden_stage(t1_event_id, t1_correction_count),
            "T2": _golden_stage(t2_event_id, t2_correction_count),
        },
    }
    (case_root / "expected.yaml").write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def _inventory_manifest(
    case_id: str,
    *,
    correction_t1_ids: tuple[str, ...] | None = None,
    correction_t2_ids: tuple[str, ...] | None = None,
) -> SimpleNamespace:
    if case_id in verifier_module._PILOT_CASE_IDS:
        correction_id = verifier_module._PILOT_CASE_CORRECTIONS[case_id]
        return SimpleNamespace(
            scope=verifier_module.AnalysisScope.PILOT,
            stages=(
                SimpleNamespace(
                    name="T1",
                    visible_submission_ids=("20200101000001",),
                ),
                SimpleNamespace(
                    name="T2",
                    visible_submission_ids=("20200101000001", correction_id),
                ),
            ),
        )
    if case_id == CORRECTION_REPLAY_CASE_ID:
        return SimpleNamespace(
            scope=verifier_module.AnalysisScope.WATCHLIST,
            stages=(
                SimpleNamespace(
                    name="T1",
                    visible_submission_ids=correction_t1_ids
                    or CORRECTION_REPLAY_SUBMISSION_IDS[:1],
                ),
                SimpleNamespace(
                    name="T2",
                    visible_submission_ids=correction_t2_ids
                    or CORRECTION_REPLAY_SUBMISSION_IDS,
                ),
            ),
        )
    raise AssertionError(f"unexpected inventory case: {case_id}")


def _build_inventory_verifier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    sources: str | None = None,
) -> tuple[_Verifier, list[str]]:
    pilot_path = tmp_path / "config/pilot-corrections.yaml"
    pilot_path.parent.mkdir(parents=True)
    pilot_path.write_text(
        yaml.safe_dump(
            {
                "correction_submission_ids": list(
                    verifier_module._PILOT_CORRECTION_IDS
                )
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    loaded_case_ids: list[str] = []

    def load_manifest(_cases_root: Path, case_id: str) -> SimpleNamespace:
        loaded_case_ids.append(case_id)
        return _inventory_manifest(case_id)

    monkeypatch.setattr(verifier_module, "_load_case_manifest", load_manifest)
    monkeypatch.setattr(
        verifier_module,
        "_load_golden_expectation",
        lambda _case_root, _case_id: SimpleNamespace(),
    )
    verifier = _Verifier(
        tmp_path,
        CORRECTION_REPLAY_CASE_ID,
        allow_synthetic=False,
    )
    verifier.__dict__["cases_root"] = tmp_path / "replay/cases"
    verifier.__dict__["sources_text"] = sources or " ".join(
        (
            *verifier_module._PILOT_CASE_IDS,
            CORRECTION_REPLAY_CASE_ID,
            *verifier_module._PILOT_CORRECTION_IDS,
            *CORRECTION_REPLAY_SUBMISSION_IDS,
            "20200101000001",
        )
    )
    return verifier, loaded_case_ids


def test_check_order_is_the_frozen_submission_contract() -> None:
    assert CHECKS == (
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


def test_synthetic_bypass_is_absent_from_public_verifier_and_cli_signatures() -> None:
    assert tuple(inspect.signature(verify_submission).parameters) == (
        "project_root",
        "case_id",
    )
    assert "allow_synthetic" not in inspect.signature(main).parameters


def test_controlled_synthetic_package_passes_every_machine_check(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)

    results = _verify_controlled_synthetic_submission(package, CASE_ID)

    assert tuple(result.name for result in results) == CHECKS
    assert all(result.passed for result in results), [
        result.line() for result in results if not result.passed
    ]


def test_current_repository_passes_approved_pilot_golden_checks() -> None:
    case_root = (
        ROOT
        / "replay/cases"
        / "pilot_payment_delay_20230922000345"
    )
    if not (case_root / "expected.yaml").is_file():
        pytest.skip("approved real pilot fixture is local and gitignored")

    results = {
        result.name: result
        for result in verify_submission(
            ROOT,
            "pilot_payment_delay_20230922000345",
        )
    }

    assert results["exactly_eight_active_companies"].passed
    assert results["unique_eight_digit_corp_codes"].passed
    assert results["fixture_checksums_and_real_submission_ids"].passed
    assert results["six_output_schemas"].passed
    assert results["triggered_evidence_coverage_100_pct"].passed
    assert results["report_numeric_traceability_100_pct"].passed
    assert results["rerun_duplicate_rate_0_pct"].passed
    assert results["pilot_watchlist_scope_mix_0"].passed


def test_golden_inventory_recognizes_exact_real_case_set() -> None:
    assert verifier_module._APPROVED_REAL_GOLDEN_CASE_IDS == frozenset(
        {
            *verifier_module._PILOT_CASE_IDS,
            CORRECTION_REPLAY_CASE_ID,
        }
    )


def test_correction_case_is_admitted_by_real_source_and_expectation_gate() -> None:
    verifier = _Verifier(
        ROOT,
        CORRECTION_REPLAY_CASE_ID,
        allow_synthetic=False,
    )
    verifier.__dict__["expected_mapping"] = {
        "verification": {"status": "human_verified"}
    }
    verifier.__dict__["sources_text"] = " ".join(
        (
            "OpenDART license collected_at",
            CORRECTION_REPLAY_CASE_ID,
            *CORRECTION_REPLAY_SUBMISSION_IDS,
        )
    )
    verifier.__dict__["watchlist"] = (
        SimpleNamespace(corp_name="에이프로젠바이오로직스", note="실제 정정 체인"),
    )
    verifier.__dict__["bundles"] = (
        SimpleNamespace(
            disclosures=(
                SimpleNamespace(corp_name="에이프로젠바이오로직스"),
            )
        ),
    )
    verifier.__dict__["golden_expectation"] = SimpleNamespace(
        stages={"T1": object(), "T2": object()},
        verification=SimpleNamespace(
            reviewer="reviewer@example.test",
            verified_at=datetime.fromisoformat("2026-07-28T12:00:00+09:00"),
        ),
    )

    verifier._validate_source_and_expectation_gate(
        set(CORRECTION_REPLAY_SUBMISSION_IDS)
    )


def test_correction_golden_fails_closed_without_human_verification(
    tmp_path: Path,
) -> None:
    case_root = tmp_path / CORRECTION_REPLAY_CASE_ID
    _write_golden_expectation(
        case_root,
        verification_status="test_only",
    )

    with pytest.raises(
        SubmissionVerificationError,
        match="golden expectation is invalid",
    ):
        verifier_module._load_golden_expectation(
            case_root,
            CORRECTION_REPLAY_CASE_ID,
        )


@pytest.mark.parametrize(
    (
        "t1_event_id",
        "t2_event_id",
        "t1_correction_count",
        "t2_correction_count",
    ),
    (
        ("CB-original", "CB-split", 0, 4),
        ("CB-original", "CB-original", 1, 4),
        ("CB-original", "CB-original", 0, 3),
    ),
)
def test_correction_golden_requires_one_event_and_zero_to_four_corrections(
    tmp_path: Path,
    t1_event_id: str,
    t2_event_id: str,
    t1_correction_count: int,
    t2_correction_count: int,
) -> None:
    case_root = tmp_path / CORRECTION_REPLAY_CASE_ID
    _write_golden_expectation(
        case_root,
        t1_event_id=t1_event_id,
        t2_event_id=t2_event_id,
        t1_correction_count=t1_correction_count,
        t2_correction_count=t2_correction_count,
    )

    with pytest.raises(SubmissionVerificationError, match="golden expectation"):
        verifier_module._load_golden_expectation(
            case_root,
            CORRECTION_REPLAY_CASE_ID,
        )


def test_golden_inventory_requires_every_correction_source_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = " ".join(
        (
            *verifier_module._PILOT_CASE_IDS,
            CORRECTION_REPLAY_CASE_ID,
            *verifier_module._PILOT_CORRECTION_IDS,
            *CORRECTION_REPLAY_SUBMISSION_IDS[:-1],
            "20200101000001",
            "20200102000002",
        )
    )
    verifier, _ = _build_inventory_verifier(
        tmp_path,
        monkeypatch,
        sources=sources,
    )

    with pytest.raises(
        SubmissionVerificationError,
        match="source/license record is incomplete",
    ):
        verifier._validate_real_scope_inventory()


def test_golden_inventory_loads_existing_and_correction_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verifier, loaded_case_ids = _build_inventory_verifier(tmp_path, monkeypatch)

    verifier._validate_real_scope_inventory()

    assert set(loaded_case_ids) == {
        *verifier_module._PILOT_CASE_IDS,
        CORRECTION_REPLAY_CASE_ID,
    }


def test_golden_output_treats_t1_diffs_as_prior_baseline_history() -> None:
    event_id = "CB-prior-correction"
    scope = verifier_module.AnalysisScope.PILOT
    t1_stage = SimpleNamespace(
        event_id=event_id,
        correction_count=1,
        signals={},
        expected_evidence_claims=("F5_DIFF",),
        material_changes=(),
        expected_changed_dimensions=(
            verifier_module.ChangeDimension.SCHEDULE,
        ),
        expected_warnings=(),
        portfolio_counts={"event_count": 1},
    )
    t2_stage = SimpleNamespace(
        event_id=event_id,
        correction_count=2,
        signals={},
        expected_evidence_claims=(),
        material_changes=(),
        expected_changed_dimensions=(),
        expected_warnings=(),
        portfolio_counts={"event_count": 1},
    )

    def capture(
        correction_count: int,
        evidence: tuple[SimpleNamespace, ...],
        dimensions: tuple[verifier_module.ChangeDimension, ...],
    ) -> SimpleNamespace:
        metrics = [
            SimpleNamespace(
                dimension=dimension,
                count=1,
                metric_code="change_event_count",
            )
            for dimension in dimensions
        ]
        metrics.append(
            SimpleNamespace(
                dimension=None,
                count=1,
                metric_code="event_count",
            )
        )
        return SimpleNamespace(
            reporting_bundle=SimpleNamespace(
                results=(
                    SimpleNamespace(
                        event_id=event_id,
                        correction_count=correction_count,
                        signals=(),
                        warning_codes=(),
                        scope=scope,
                    ),
                ),
                evidence=evidence,
                portfolio_analyses=(
                    SimpleNamespace(scope=scope, metrics=tuple(metrics)),
                ),
            )
        )

    verifier = _Verifier.__new__(_Verifier)
    verifier.__dict__["golden_expectation"] = SimpleNamespace(
        stages={"T1": t1_stage, "T2": t2_stage}
    )
    t1 = capture(
        1,
        (
            SimpleNamespace(
                event_id=event_id,
                claim_code="F5_DIFF",
                field_or_account="historical_payment_date",
            ),
        ),
        (verifier_module.ChangeDimension.SCHEDULE,),
    )
    t2 = capture(2, (), ())

    verifier._validate_golden_outputs((t1, t2))


def test_golden_change_resolves_nested_values_from_parent_evidence() -> None:
    event_id = "CB-counterparty"
    field = "counterparty_metadata.max_shareholder_name"
    capture = SimpleNamespace(
        reporting_bundle=SimpleNamespace(
            evidence=(
                SimpleNamespace(
                    event_id=event_id,
                    claim_code="F5_BEFORE:counterparty_metadata",
                    field_or_account="counterparty_metadata",
                    normalized_value={"max_shareholder_name": "조은희"},
                    result=None,
                ),
                SimpleNamespace(
                    event_id=event_id,
                    claim_code="F5_AFTER:counterparty_metadata",
                    field_or_account="counterparty_metadata",
                    normalized_value={
                        "max_shareholder_name": "엑셀시아캔디엑스사모투자합자회사"
                    },
                    result=None,
                ),
                SimpleNamespace(
                    event_id=event_id,
                    claim_code="F5_DIFF",
                    field_or_account=field,
                    normalized_value=None,
                    result={"changed": True, "material": False},
                ),
            )
        )
    )
    expected = verifier_module._GoldenChange(
        field=field,
        before="조은희",
        after="엑셀시아캔디엑스사모투자합자회사",
        direction="changed",
        material=False,
    )

    verifier_module._validate_golden_change(
        capture,
        event_id,
        expected,
        stage_name="T2",
    )


def test_golden_inventory_rejects_inexact_correction_visibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verifier, _ = _build_inventory_verifier(tmp_path, monkeypatch)

    def load_manifest(_cases_root: Path, case_id: str) -> SimpleNamespace:
        if case_id == CORRECTION_REPLAY_CASE_ID:
            return _inventory_manifest(
                case_id,
                correction_t2_ids=CORRECTION_REPLAY_SUBMISSION_IDS[:-1],
            )
        return _inventory_manifest(case_id)

    monkeypatch.setattr(verifier_module, "_load_case_manifest", load_manifest)

    with pytest.raises(
        SubmissionVerificationError,
        match="correction Replay case",
    ):
        verifier._validate_real_scope_inventory()


def test_unsafe_case_id_fails_without_resolving_outside_project(
    tmp_path: Path,
) -> None:
    results = verify_submission(tmp_path, "../outside")

    assert tuple(result.name for result in results) == CHECKS
    assert all(not result.passed for result in results)
    assert all("safe case_id" in result.detail for result in results)


def test_submission_inputs_cannot_escape_the_package_root(tmp_path: Path) -> None:
    package = _build_controlled_package(tmp_path / "package")
    external = tmp_path / "external"
    external.mkdir()
    external_watchlist = external / "watchlist.csv"
    external_cases = external / "cases"
    shutil.move(package / "config/watchlist.csv", external_watchlist)
    shutil.move(package / "replay/cases", external_cases)

    config_path = package / "config/config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["monitoring"]["watchlist_path"] = str(external_watchlist)
    config["replay"]["cases_root"] = str(external_cases)
    config_path.write_text(
        yaml.safe_dump(config, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    results = _result_map(package)

    assert not results["exactly_eight_active_companies"].passed
    assert "outside project root" in results["exactly_eight_active_companies"].detail
    assert not results["fixture_checksums_and_real_submission_ids"].passed
    assert (
        "outside project root"
        in results["fixture_checksums_and_real_submission_ids"].detail
    )


def test_acceptance_never_uses_external_output_or_state_destinations(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path / "package")
    external_output = tmp_path / "external-output"
    external_state = tmp_path / "external-state"
    config_path = package / "config/config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["outputs"]["root_dir"] = str(external_output)
    config["replay"]["state_root"] = str(external_state)
    config_path.write_text(
        yaml.safe_dump(config, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    results = _result_map(package)

    assert not results["six_output_schemas"].passed
    assert "outside project root" in results["six_output_schemas"].detail
    assert not results["rerun_duplicate_rate_0_pct"].passed
    assert not external_output.exists()
    assert not external_state.exists()


def test_secret_scan_rejects_nonexample_env_files(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / ".env.local").write_text(
        "UPSTAGE_API_KEY=\n",
        encoding="utf-8",
    )

    assert ".env.local" in _scan_secrets(package)


def test_secret_scan_rejects_untraversed_directory_symlinks(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (external / ".env").write_text("UPSTAGE_API_KEY=\n", encoding="utf-8")
    link = package / "linked-secrets"
    try:
        link.symlink_to(external, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlink unavailable: {exc}")

    assert "linked-secrets" in _scan_secrets(package)


def test_secret_scan_does_not_blanket_skip_superpowers(tmp_path: Path) -> None:
    package = tmp_path / "package"
    secret_directory = package / ".superpowers" / "user-content"
    secret_directory.mkdir(parents=True)
    secret_path = secret_directory / "credential.txt"
    secret_path.write_text(
        "UPSTAGE_API_KEY="
        + "sk-"
        + "live-"
        + "1234567890abcdefghijklmnop\n",
        encoding="utf-8",
    )

    assert ".superpowers/user-content/credential.txt" in _scan_secrets(package)


def test_secret_scan_skips_nested_worktrees_and_vendored_dependencies(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    for relative in (
        ".worktrees/other-checkout/review.diff",
        "node_modules/example/vendor.js",
    ):
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "UPSTAGE_API_KEY="
            + "sk-"
            + "live-"
            + "1234567890abcdefghijklmnop\n",
            encoding="utf-8",
        )

    assert _scan_secrets(package) == ()


def test_manifest_tamper_and_secret_or_live_claim_are_detected(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)
    disclosures = package / "replay/cases" / CASE_ID / "disclosures.json"
    original_disclosures = disclosures.read_bytes()
    disclosures.write_bytes(original_disclosures + b"\n")

    tampered = _result_map(package)
    assert not tampered["fixture_checksums_and_real_submission_ids"].passed
    assert "checksum" in tampered["fixture_checksums_and_real_submission_ids"].detail

    disclosures.write_bytes(original_disclosures)
    env_path = package / ".env"
    env_path.write_text(
        "UPSTAGE_API_KEY="
        + "sk-"
        + "live-"
        + "1234567890abcdefghijklmnop\n",
        encoding="utf-8",
    )
    leaked = _result_map(package)
    assert not leaked["secret_scan_clean"].passed
    env_path.unlink()

    readme_path = package / "README.md"
    original_readme = readme_path.read_text(encoding="utf-8")
    readme_path.write_text(
        original_readme + "\npython scripts/run_agent.py --mode live\n",
        encoding="utf-8",
    )
    live_claim = _result_map(package)
    assert not live_claim["no_live_capability_claim"].passed


@pytest.mark.parametrize(
    "claim",
    (
        "OpenDART 실시간 모니터링을 지원합니다.",
        "예약 실행을 지원합니다.",
        "외부 알림을 전송합니다.",
        "대시보드를 제공합니다.",
        "데이터베이스 저장을 지원합니다.",
        "SignalDART supports live monitoring.",
        "SignalDART provides scheduling and alerts.",
        "A dashboard and database are available.",
    ),
)
def test_positive_unsupported_capability_vocabulary_is_detected(
    claim: str,
) -> None:
    assert _contains_positive_capability_claim(claim)


@pytest.mark.parametrize(
    "boundary",
    (
        "실시간 모니터링을 지원하지 않습니다.",
        "예약 실행, 알림, 대시보드, 데이터베이스는 지원하지 않습니다.",
        "Live monitoring and scheduling are not supported.",
    ),
)
def test_negative_capability_boundaries_are_not_false_positives(
    boundary: str,
) -> None:
    assert not _contains_positive_capability_claim(boundary)


def test_duplicate_manifest_yaml_key_is_rejected_before_acceptance(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)
    manifest = package / "replay/cases" / CASE_ID / "manifest.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + f"\ncase_id: {CASE_ID}\n",
        encoding="utf-8",
    )

    results = _result_map(package)

    assert not results["fixture_checksums_and_real_submission_ids"].passed
    assert "duplicate YAML key" in results[
        "fixture_checksums_and_real_submission_ids"
    ].detail


def test_real_mode_never_accepts_controlled_synthetic_fixture(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)

    results = _result_map(package, allow_synthetic=False)

    assert not results["fixture_checksums_and_real_submission_ids"].passed
    assert "PENDING" in results["fixture_checksums_and_real_submission_ids"].detail


def test_real_gate_rejects_a_synthetic_fixture_renamed_as_an_approved_case(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)
    approved_case_id = "pilot_payment_delay_20230922000345"
    old_case = package / "replay/cases" / CASE_ID
    case_root = package / "replay/cases" / approved_case_id
    old_case.rename(case_root)

    manifest_path = case_root / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["case_id"] = approved_case_id
    manifest_path.write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (case_root / "expected.yaml").write_text(
        "verification:\n"
        "  status: human_verified\n"
        "  reviewer: reviewer@example.test\n"
        "  verified_at: 2026-07-28T12:00:00+09:00\n",
        encoding="utf-8",
    )
    watchlist = package / "config/watchlist.csv"
    watchlist.write_text(
        watchlist.read_text(encoding="utf-8").replace("Synthetic", "Verified"),
        encoding="utf-8",
    )
    sources = package / "references/sources-and-licenses.md"
    sources.write_text(
        sources.read_text(encoding="utf-8").replace(CASE_ID, approved_case_id)
        + "\n- submissions: 20260701000001, 20260710000002\n",
        encoding="utf-8",
    )

    results = {
        result.name: result
        for result in verify_submission(package, approved_case_id)
    }

    fixture_check = results["fixture_checksums_and_real_submission_ids"]
    assert not fixture_check.passed
    assert "placeholder" in fixture_check.detail

    disclosures_path = case_root / "disclosures.json"
    disclosures = json.loads(disclosures_path.read_text(encoding="utf-8"))
    for disclosure in disclosures["list"]:
        disclosure["corp_name"] = "Verified Corp"
    disclosure_bytes = json.dumps(
        disclosures,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    disclosures_path.write_bytes(disclosure_bytes)
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["path"] == "disclosures.json":
            entry["sha256"] = hashlib.sha256(disclosure_bytes).hexdigest()
    manifest_path.write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    results = {
        result.name: result
        for result in verify_submission(package, approved_case_id)
    }
    fixture_check = results["fixture_checksums_and_real_submission_ids"]
    assert not fixture_check.passed
    assert "golden expectation" in fixture_check.detail

    (case_root / "expected.yaml").write_text(
        "schema_version: '1.0'\n"
        f"case_id: {approved_case_id}\n"
        "verification:\n"
        "  status: human_verified\n"
        "  reviewer: reviewer@example.test\n"
        "  verified_at: 2026-07-28T12:00:00+09:00\n"
        "stages:\n"
        "  T1:\n"
        "    event_id: CB-deliberately-wrong\n"
        "    correction_count: 0\n"
        "  T2:\n"
        "    event_id: CB-deliberately-wrong\n"
        "    correction_count: 1\n",
        encoding="utf-8",
    )
    results = {
        result.name: result
        for result in verify_submission(package, approved_case_id)
    }
    fixture_check = results["fixture_checksums_and_real_submission_ids"]
    assert not fixture_check.passed
    assert "golden expectation" in fixture_check.detail

    (case_root / "expected.yaml").write_text(
        "schema_version: '1.0'\n"
        f"case_id: {approved_case_id}\n"
        "verification:\n"
        "  status: human_verified\n"
        "  reviewer: reviewer@example.test\n"
        "  verified_at: 2026-07-28T12:00:00+09:00\n"
        "stages:\n"
        "  T1:\n"
        "    event_id: CB-deliberately-wrong\n"
        "    correction_count: 0\n"
        "    signals: {F5: not_applicable}\n"
        "    expected_evidence_claims: [FILING_DATE]\n"
        "    material_changes: []\n"
        "    expected_changed_dimensions: []\n"
        "    expected_warnings: []\n"
        "    portfolio_counts: {event_count: 1}\n"
        "  T2:\n"
        "    event_id: CB-deliberately-wrong\n"
        "    correction_count: 1\n"
        "    signals: {F5: triggered}\n"
        "    expected_evidence_claims: [F5_DIFF]\n"
        "    material_changes:\n"
        "      - field: payment_date\n"
        "        before: '2026-08-01'\n"
        "        after: '2026-09-15'\n"
        "        direction: delayed\n"
        "        delta_days: 45\n"
        "        material: true\n"
        "    expected_changed_dimensions: [schedule]\n"
        "    expected_warnings: []\n"
        "    portfolio_counts: {event_count: 1}\n",
        encoding="utf-8",
    )
    results = {
        result.name: result
        for result in verify_submission(package, approved_case_id)
    }
    assert results["fixture_checksums_and_real_submission_ids"].passed
    golden_check = results["report_numeric_traceability_100_pct"]
    assert not golden_check.passed
    assert "golden expectation" in golden_check.detail


def test_cli_prints_one_deterministic_line_per_check_and_uses_exit_status(
    tmp_path: Path,
    capsys: object,
    monkeypatch: object,
) -> None:
    package = _build_controlled_package(tmp_path)
    monkeypatch.setattr(  # type: ignore[attr-defined]
        verifier_module,
        "verify_submission",
        lambda _root, _case_id: tuple(
            CheckResult(name=name, passed=True, detail="controlled test verdict")
            for name in CHECKS
        ),
    )

    exit_code = main(
        ["--case-id", CASE_ID],
        project_root=package,
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    lines = captured.out.splitlines()

    assert exit_code == 0
    assert len(lines) == len(CHECKS)
    assert all(
        line.startswith(f"PASS {check}:")
        for line, check in zip(lines, CHECKS, strict=True)
    )


def test_acceptance_execution_is_offline_and_does_not_mutate_fixture(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    package = _build_controlled_package(tmp_path)
    fixture_root = package / "replay/cases" / CASE_ID
    before = {
        path.relative_to(fixture_root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in fixture_root.rglob("*")
        if path.is_file()
    }
    for name in (
        "OPENDART_API_KEY",
        "UPSTAGE_API_KEY",
        "UPSTAGE_DOCUMENT_AI_URL",
        "UPSTAGE_SOLAR_URL",
    ):
        monkeypatch.delenv(name, raising=False)  # type: ignore[attr-defined]

    results = _verify_controlled_synthetic_submission(package, CASE_ID)
    after = {
        path.relative_to(fixture_root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in fixture_root.rglob("*")
        if path.is_file()
    }

    assert all(result.passed for result in results)
    assert after == before
    assert not (package / "state/replay" / CASE_ID).exists()
    assert not any(
        path.name == "run_log.json"
        for path in (package / "outputs").glob("*/run_log.json")
    )


def test_acceptance_rejects_a_correction_split_into_a_second_event(
    tmp_path: Path,
) -> None:
    package = _build_controlled_package(tmp_path)
    acceptance = _Verifier(
        package,
        CASE_ID,
        allow_synthetic=True,
    ).acceptance
    second = acceptance.runs[1]
    split_result = second.reporting_bundle.results[0].model_copy(
        update={"event_id": "CB-split-correction"}
    )
    split_bundle = second.reporting_bundle.model_copy(
        update={"results": [split_result]}
    )
    split_acceptance = replace(
        acceptance,
        runs=(
            acceptance.runs[0],
            replace(second, reporting_bundle=split_bundle),
            acceptance.runs[2],
        ),
    )

    with pytest.raises(SubmissionVerificationError, match="same event_id"):
        _validate_correction_event_continuity(split_acceptance)


def test_correction_continuity_accepts_four_new_versions_in_one_stage() -> None:
    event_id = "CB-00101044-20260526-20"
    visible_ids = CORRECTION_REPLAY_SUBMISSION_IDS

    def capture(
        stage_ids: tuple[str, ...],
        latest_submission_id: str,
        correction_count: int,
    ) -> SimpleNamespace:
        result = SimpleNamespace(
            event_id=event_id,
            latest_submission_id=latest_submission_id,
            correction_count=correction_count,
        )
        return SimpleNamespace(
            reporting_bundle=SimpleNamespace(results=(result,)),
            replay_bundle=SimpleNamespace(
                stage=SimpleNamespace(visible_submission_ids=stage_ids)
            ),
        )

    def registry(
        submission_ids: tuple[str, ...],
        correction_count: int,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            events=(
                SimpleNamespace(
                    event_id=event_id,
                    submission_ids=submission_ids,
                    correction_count=correction_count,
                ),
            )
        )

    acceptance = SimpleNamespace(
        runs=(
            capture(visible_ids[:1], visible_ids[0], 0),
            capture(visible_ids, visible_ids[-1], 4),
            capture(visible_ids, visible_ids[-1], 4),
        ),
        registries=(
            registry(visible_ids[:1], 0),
            registry(visible_ids, 4),
            registry(visible_ids, 4),
        ),
    )

    _validate_correction_event_continuity(acceptance)


def test_run_agent_parser_used_by_documented_commands_remains_replay_only() -> None:
    assert (
        run_agent_main(
            ["--case-id", CASE_ID, "--stage", "T1"],
            dependency_factory=lambda _: (_ for _ in ()).throw(RuntimeError("stop")),
        )
        == 1
    )
