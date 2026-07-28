from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]


def _load_script():
    path = ROOT / "scripts" / "prepare_document_cache.py"
    spec = importlib.util.spec_from_file_location(
        "prepare_document_cache_cli",
        path,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_reports_live_and_cached_preparation_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    monkeypatch.setenv("UPSTAGE_API_KEY", "test-key")
    monkeypatch.setattr(module, "load_handoff_bundle", lambda path: "bundle")
    monkeypatch.setattr(module, "load_stage_plan", lambda path: "plan")
    monkeypatch.setattr(
        module,
        "UpstageDocumentExtractor",
        lambda **kwargs: "extractor",
    )

    def fake_prepare(
        bundle,
        plan,
        cache_root,
        extractor,
        *,
        result_observer,
    ):
        assert (bundle, plan, extractor) == ("bundle", "plan", "extractor")
        assert cache_root == tmp_path / "cache"
        result_observer("20260526000523", "live")
        result_observer("20260602000430", "cache")
        return ("20260526000523", "20260602000430")

    monkeypatch.setattr(module, "prepare_document_cache", fake_prepare)

    result = module.main(
        [
            "--handoff-root",
            str(tmp_path / "handoff"),
            "--stage-plan",
            str(tmp_path / "stage-plan.yaml"),
            "--cache-root",
            str(tmp_path / "cache"),
        ]
    )

    assert result == 0
    assert capsys.readouterr().out == (
        "prepared_submission_id=20260526000523 source=live\n"
        "prepared_submission_id=20260602000430 source=cache\n"
    )
