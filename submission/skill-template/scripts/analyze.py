"""Run one packaged SignalDART Replay stage for Timely."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType


SKILL_ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "watchlist-8-correction-replay-20260728"
VALID_STAGES = ("T1", "T2")


def _load_runner() -> ModuleType:
    runner_path = SKILL_ROOT / "scripts" / "run_agent.py"
    spec = importlib.util.spec_from_file_location("signaldart_packaged_runner", runner_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load packaged SignalDART runner")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_stage(stage: str, reset_state: bool = False) -> int:
    """Execute a validated offline Replay stage through the frozen runner."""

    normalized_stage = stage.upper()
    if normalized_stage not in VALID_STAGES:
        raise ValueError("stage must be T1 or T2")
    runner = _load_runner()
    arguments = [
        "--config",
        str(SKILL_ROOT / "config" / "defaults.yaml"),
        "--case-id",
        CASE_ID,
        "--stage",
        normalized_stage,
    ]
    if reset_state:
        arguments.append("--reset-state")
    return int(runner.main(arguments))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one packaged SignalDART Replay stage"
    )
    parser.add_argument("--stage", required=True, choices=VALID_STAGES)
    parser.add_argument("--reset-state", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        return run_stage(args.stage, args.reset_state)
    except SystemExit as error:
        return int(error.code)
    except (RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
