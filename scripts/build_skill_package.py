"""Stage the inputs for the standalone SignalDART Timely Skill package."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from signaldart.skill_packaging import (
    BuildRequest,
    PackageBuildError,
    stage_skill_tree,
)


CASE_ID = "watchlist-8-correction-replay-20260728"
EXPECTED_DOCUMENTS = (
    "20260526000523.zip",
    "20260602000430.zip",
    "20260619000567.zip",
    "20260623000426.zip",
    "20260629000396.zip",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the standalone SignalDART Timely Skill package"
    )
    parser.add_argument("--case-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--case-id", default=CASE_ID)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.output.exists() and not args.overwrite:
        print(
            f"error: output already exists (use --overwrite): {args.output}",
            file=sys.stderr,
        )
        return 2

    request = BuildRequest(
        repo_root=PROJECT_ROOT,
        template_root=PROJECT_ROOT / "submission" / "skill-template",
        case_root=args.case_root,
        output_zip=args.output,
        case_id=args.case_id,
        expected_documents=EXPECTED_DOCUMENTS,
    )
    try:
        with tempfile.TemporaryDirectory(prefix="signaldart-skill-") as temporary:
            summary = stage_skill_tree(
                request, Path(temporary) / "skills" / "data-analysis"
            )
    except (OSError, PackageBuildError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
