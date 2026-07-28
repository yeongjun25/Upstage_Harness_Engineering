"""Replay-only SignalDART command line entry point."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root / "src"))

from signaldart.config import ConfigError, load_settings_bytes
from signaldart.document_ai import (
    DocumentExtractionError,
    UpstageDocumentExtractor,
)
from signaldart.replay_loader import ReplayCaseError, load_replay_case
from signaldart.reporting import write_outputs
from signaldart.runner import (
    RunnerValidationError,
    run_replay,
)
from signaldart.schemas import (
    DocumentExtractionRequest,
    ReplayRunRequest,
    RunStatus,
    RunnerDependencies,
    SolarRequest,
)
from signaldart.solar import SolarGenerationError, UpstageSolarGenerator
from signaldart.state_store import ReplayStateStore, StateValidationError


class _UnavailableDocumentExtractor:
    network_capable = False

    def __init__(self, adapter_version: str) -> None:
        self.adapter_version = adapter_version

    def extract(self, request: DocumentExtractionRequest) -> Any:
        raise DocumentExtractionError("Document AI credential is unavailable")


class _UnavailableSolarGenerator:
    adapter_version = "harness-solar-open-2-v1"
    network_capable = False

    def generate(self, request: SolarRequest) -> Any:
        raise SolarGenerationError("Solar credential or endpoint is unavailable")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one validated SignalDART Replay stage"
    )
    parser.add_argument("--config", default="config/config.yaml")
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--reset-state", action="store_true")
    return parser


def build_dependencies(config_path: Path) -> RunnerDependencies:
    config_snapshot = _read_config_snapshot(config_path)
    settings = load_settings_bytes(config_snapshot)
    project_root = _configuration_root(config_path)
    state_root = _configured_path(settings.replay.state_root, project_root)
    api_key = os.environ.get("UPSTAGE_API_KEY")

    if settings.document_ai.mode == "prefer_live":
        document_kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout_seconds": settings.open_dart.timeout_seconds,
            "max_attempts": settings.open_dart.retry_count,
        }
        document_endpoint = os.environ.get("UPSTAGE_DOCUMENT_AI_URL")
        if document_endpoint:
            document_kwargs["endpoint"] = document_endpoint
        document_extractor: Any = UpstageDocumentExtractor(**document_kwargs)
    else:
        document_extractor = _UnavailableDocumentExtractor(
            settings.document_ai.adapter_version
        )

    solar_endpoint = os.environ.get("UPSTAGE_SOLAR_URL")
    if settings.solar.mode == "prefer_live" and solar_endpoint:
        narrative_generator: Any = UpstageSolarGenerator(
            endpoint=solar_endpoint,
            api_key=api_key,
            model=settings.solar.model,
            timeout_seconds=settings.open_dart.timeout_seconds,
            max_attempts=settings.open_dart.retry_count,
        )
    else:
        narrative_generator = _UnavailableSolarGenerator()

    return RunnerDependencies(
        config_snapshot=config_snapshot,
        replay_loader=load_replay_case,
        state_store=ReplayStateStore(state_root),
        document_extractor=document_extractor,
        narrative_generator=narrative_generator,
        reporter=write_outputs,
        clock=lambda: datetime.now(UTC),
    )


def _read_config_snapshot(path: Path) -> bytes:
    flags = os.O_RDONLY
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ConfigError("could not open settings snapshot") from exc
    try:
        opened = os.fstat(descriptor)
        current = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or stat.S_ISLNK(current.st_mode)
            or (opened.st_dev, opened.st_ino)
            != (current.st_dev, current.st_ino)
        ):
            raise ConfigError(
                "settings snapshot must be one real regular file"
            )
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise ConfigError("could not read settings snapshot") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def main(
    argv: Sequence[str] | None = None,
    *,
    dependency_factory: Callable[[Path], Any] = build_dependencies,
    runner: Callable[[ReplayRunRequest, Any], Any] = run_replay,
) -> int:
    args = build_parser().parse_args(argv)
    config_path = Path(args.config)
    request = ReplayRunRequest(
        config_path=str(config_path),
        case_id=args.case_id,
        stage=args.stage,
        reset_state=args.reset_state,
    )
    try:
        dependencies = dependency_factory(config_path)
        run_log = runner(request, dependencies)
    except (ConfigError, ReplayCaseError, RunnerValidationError, StateValidationError) as exc:
        _print_error(exc)
        return 2
    except Exception as exc:
        _print_error(exc)
        return 1

    if run_log.run_status in {RunStatus.SUCCESS, RunStatus.PARTIAL_SUCCESS}:
        print(f"{run_log.run_status.value}: {run_log.output_path}")
        return 0
    _print_error(RuntimeError("Replay run reported failed status"))
    return 1


def _configuration_root(config_path: Path) -> Path:
    resolved = config_path.resolve()
    return resolved.parent.parent if resolved.parent.name == "config" else resolved.parent


def _configured_path(raw: str, project_root: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else project_root / path


def _print_error(error: BaseException) -> None:
    detail = str(error).strip() or error.__class__.__name__
    print(f"error: {detail}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
