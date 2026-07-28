"""Convert a verified teammate OpenDART handoff into a Replay case."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

if __package__ in {None, ""}:
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root / "src"))

from signaldart.config import load_watchlist
from signaldart.handoff_adapter import (
    build_replay_case,
    load_handoff_bundle,
    load_stage_plan,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Build an immutable SignalDART Replay case from a teammate handoff"
        )
    )
    parser.add_argument("--handoff-root", required=True, type=Path)
    parser.add_argument("--stage-plan", required=True, type=Path)
    parser.add_argument("--watchlist", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument(
        "--preseeded-document-cache-root",
        type=Path,
    )
    return parser


def main(args: argparse.Namespace) -> int:
    bundle = load_handoff_bundle(args.handoff_root)
    stage_plan = load_stage_plan(args.stage_plan)
    watchlist = load_watchlist(args.watchlist, required_active_count=8)
    case_path = build_replay_case(
        bundle,
        stage_plan,
        watchlist,
        args.output_root,
        preseeded_document_cache_root=(
            args.preseeded_document_cache_root
        ),
    )
    print(case_path)
    return 0


def cli(argv: Sequence[str] | None = None) -> int:
    try:
        return main(build_parser().parse_args(argv))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
