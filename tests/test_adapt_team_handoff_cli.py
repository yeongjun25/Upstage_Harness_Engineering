from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _load_test_support():
    path = ROOT / "tests" / "test_handoff_adapter.py"
    spec = importlib.util.spec_from_file_location("handoff_test_support", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SUPPORT = _load_test_support()


def _load_script():
    path = ROOT / "scripts" / "adapt_team_handoff.py"
    spec = importlib.util.spec_from_file_location("adapt_team_handoff", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _args(module, tmp_path: Path):
    source_root = tmp_path / "handoff"
    SUPPORT._write_handoff(
        source_root,
        entries=SUPPORT._complete_source_entries(),
    )
    stage_plan = tmp_path / "stage-plan.yaml"
    SUPPORT._write_stage_plan(stage_plan)
    output_root = tmp_path / "replay" / "cases"
    return module.build_parser().parse_args(
        [
            "--handoff-root",
            str(source_root),
            "--stage-plan",
            str(stage_plan),
            "--watchlist",
            str(ROOT / "config" / "watchlist.csv"),
            "--output-root",
            str(output_root),
        ]
    )


def test_cli_builds_case_and_prints_only_promoted_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_script()
    args = _args(module, tmp_path)

    result = module.main(args)

    expected = (args.output_root.resolve() / "watchlist-8-cb")
    assert result == 0
    assert capsys.readouterr().out == f"{expected}\n"
    assert expected.is_dir()


def test_cli_refuses_existing_case_without_changing_it(
    tmp_path: Path,
) -> None:
    module = _load_script()
    args = _args(module, tmp_path)
    module.main(args)
    case_path = args.output_root.resolve() / "watchlist-8-cb"
    manifest_before = (case_path / "manifest.yaml").read_bytes()

    with pytest.raises(FileExistsError, match="already exists"):
        module.main(args)

    assert (case_path / "manifest.yaml").read_bytes() == manifest_before


def test_cli_missing_handoff_leaves_no_partial_case(tmp_path: Path) -> None:
    module = _load_script()
    output_root = tmp_path / "replay" / "cases"
    args = module.build_parser().parse_args(
        [
            "--handoff-root",
            str(tmp_path / "missing"),
            "--stage-plan",
            str(tmp_path / "missing-plan.yaml"),
            "--watchlist",
            str(ROOT / "config" / "watchlist.csv"),
            "--output-root",
            str(output_root),
        ]
    )

    with pytest.raises(ValueError):
        module.main(args)

    assert not output_root.exists()
