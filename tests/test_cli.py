from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

import signaldart.runner as runner_module
from scripts.run_agent import build_dependencies, build_parser, main
from signaldart.config import ConfigError
from signaldart.replay_loader import ReplayCaseError
from signaldart.runner import RunnerExecutionError
from signaldart.schemas import RunLog, RunStatus
from signaldart.state_store import StateCommitError
from tests.test_replay_integration import make_harness


def _run_log(status: RunStatus) -> RunLog:
    timestamp = datetime(2026, 7, 28, 1, 2, 3, tzinfo=UTC)
    return RunLog(
        run_id="run-cli",
        mode="replay",
        case_id="case-a",
        stage="T1",
        started_at=timestamp,
        finished_at=timestamp,
        run_status=status,
        output_path="outputs/run-cli",
    )


def _args(config: str = "config/config.yaml") -> list[str]:
    return [
        "--config",
        config,
        "--case-id",
        "case-a",
        "--stage",
        "T1",
    ]


def test_parser_exposes_only_the_four_replay_arguments() -> None:
    parser = build_parser()
    option_strings = {
        option
        for action in parser._actions
        for option in action.option_strings
        if option != "--help"
    }

    assert option_strings == {
        "-h",
        "--config",
        "--case-id",
        "--stage",
        "--reset-state",
    }
    assert "--mode" not in option_strings
    assert "--live" not in option_strings


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--case-id", "case-a"],
        ["--stage", "T1"],
        ["--case-id", "case-a", "--stage", "T1", "--mode", "fake"],
    ],
)
def test_argument_errors_exit_two(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(argv)

    assert raised.value.code == 2


@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCESS, RunStatus.PARTIAL_SUCCESS],
)
def test_success_and_partial_success_exit_zero(status: RunStatus) -> None:
    captured: dict[str, Any] = {}

    def dependency_factory(config_path: Path) -> object:
        captured["config_path"] = config_path
        return object()

    def runner(request: Any, dependencies: Any) -> RunLog:
        captured["request"] = request
        captured["dependencies"] = dependencies
        return _run_log(status)

    exit_code = main(
        ["--case-id", "case-a", "--stage", "T1", "--reset-state"],
        dependency_factory=dependency_factory,
        runner=runner,
    )

    assert exit_code == 0
    assert captured["config_path"] == Path("config/config.yaml")
    assert captured["request"].reset_state is True
    assert captured["dependencies"] is not None


@pytest.mark.parametrize(
    "error",
    [
        RunnerExecutionError("runtime"),
        StateCommitError("state commit"),
        RuntimeError("unexpected"),
    ],
)
def test_runtime_failures_exit_one_and_print_a_concise_error(
    error: Exception,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def runner(request: Any, dependencies: Any) -> RunLog:
        raise error

    exit_code = main(
        _args(),
        dependency_factory=lambda path: object(),
        runner=runner,
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert str(error) in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    "error",
    [
        ConfigError("bad config"),
        ReplayCaseError("bad manifest or stage"),
    ],
)
def test_config_and_manifest_failures_exit_two(
    error: Exception,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def runner(request: Any, dependencies: Any) -> RunLog:
        raise error

    exit_code = main(
        _args(),
        dependency_factory=lambda path: object(),
        runner=runner,
    )

    assert exit_code == 2
    captured = capsys.readouterr()
    assert str(error) in captured.err
    assert "Traceback" not in captured.err


def test_dependency_config_failure_exits_two(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def dependency_factory(config_path: Path) -> object:
        raise ConfigError("cannot load config")

    exit_code = main(
        _args(),
        dependency_factory=dependency_factory,
        runner=lambda request, dependencies: _run_log(RunStatus.SUCCESS),
    )

    assert exit_code == 2
    assert "cannot load config" in capsys.readouterr().err


def test_cli_runs_the_real_partial_replay_pipeline_without_network(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)

    exit_code = main(
        [
            "--config",
            str(harness.config_path),
            "--case-id",
            "replay_loader_case",
            "--stage",
            "T1",
            "--reset-state",
        ],
        dependency_factory=lambda path: harness.dependencies,
    )

    assert exit_code == 0
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.last_completed_stage == "T1"
    assert len(registry.events) == 1


def test_cli_dependencies_and_runner_share_one_config_snapshot(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    snapshot = harness.config_path.read_bytes()
    dependencies = build_dependencies(harness.config_path)
    assert dependencies.config_snapshot == snapshot
    assert (
        dependencies.document_extractor.adapter_version
        == "upstage-document-parse-v2"
    )
    changed = yaml.safe_load(snapshot.decode("utf-8"))
    changed["outputs"]["root_dir"] = str(tmp_path / "changed-output")
    harness.config_path.write_text(
        yaml.safe_dump(changed, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--config",
            str(harness.config_path),
            "--case-id",
            "replay_loader_case",
            "--stage",
            "T1",
            "--reset-state",
        ],
        dependency_factory=lambda path: dependencies,
    )

    assert exit_code == 0
    assert harness.output_root.is_dir()
    assert not (tmp_path / "changed-output").exists()


def test_cli_returns_one_when_all_event_work_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = make_harness(tmp_path)

    def fail_every_submission(**kwargs: Any) -> Any:
        raise RuntimeError("all event work failed")

    monkeypatch.setattr(
        runner_module,
        "_process_new_submission",
        fail_every_submission,
    )
    exit_code = main(
        [
            "--config",
            str(harness.config_path),
            "--case-id",
            "replay_loader_case",
            "--stage",
            "T1",
            "--reset-state",
        ],
        dependency_factory=lambda path: harness.dependencies,
    )

    assert exit_code == 1
    assert "all Replay event analyses failed" in capsys.readouterr().err
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.last_completed_stage is None
    assert not registry.events
