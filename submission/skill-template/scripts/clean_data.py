"""Validate the packaged SignalDART Replay inputs without network access."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "watchlist-8-correction-replay-20260728"
VALID_STAGES = frozenset({"T1", "T2"})


def _load_replay_dependencies() -> tuple[Any, Any]:
    """Load the packaged Runner dependencies only for a real validation run."""
    src_root = SKILL_ROOT / "src"
    if str(src_root) not in sys.path:
        sys.path.insert(0, str(src_root))
    from signaldart.config import load_watchlist
    from signaldart.replay_loader import load_replay_case

    return load_watchlist, load_replay_case


def validate_case(stage: str) -> dict[str, Any]:
    """Return a compact validation result for one immutable Replay stage."""

    normalized_stage = stage.upper()
    if normalized_stage not in VALID_STAGES:
        raise ValueError("stage must be T1 or T2")

    load_watchlist, load_replay_case = _load_replay_dependencies()
    load_watchlist(SKILL_ROOT / "config" / "watchlist.csv", required_active_count=8)
    bundle = load_replay_case(
        SKILL_ROOT / "replay" / "cases",
        CASE_ID,
        normalized_stage,
    )
    return {
        "case_id": CASE_ID,
        "stage": normalized_stage,
        "submission_count": len(bundle.stage.visible_submission_ids),
        "scope": bundle.scope.value,
        "network_required": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate the packaged SignalDART Replay case"
    )
    parser.add_argument("--stage", required=True, choices=sorted(VALID_STAGES))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        result = validate_case(args.stage)
    except (SystemExit, ValueError) as error:
        if isinstance(error, SystemExit):
            return int(error.code)
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
