"""Prepare validated Document AI records for a document-backed Replay plan."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence


if __package__ in {None, ""}:
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root / "src"))

from signaldart.document_ai import UpstageDocumentExtractor  # noqa: E402
from signaldart.document_cache_prep import (  # noqa: E402
    DocumentCachePreparationError,
    prepare_document_cache,
)
from signaldart.handoff_adapter import (  # noqa: E402
    HandoffError,
    load_handoff_bundle,
    load_stage_plan,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare checksum-bound SignalDART Document AI cache records"
    )
    parser.add_argument("--handoff-root", required=True, type=Path)
    parser.add_argument("--stage-plan", required=True, type=Path)
    parser.add_argument("--cache-root", required=True, type=Path)
    parser.add_argument("--endpoint")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    api_key = os.environ.get("UPSTAGE_API_KEY", "")
    if not api_key:
        print("UPSTAGE_API_KEY environment variable is required", file=sys.stderr)
        return 2
    kwargs = {"api_key": api_key}
    if args.endpoint:
        kwargs["endpoint"] = args.endpoint
    prepared_sources: dict[str, str] = {}

    def record_source(submission_id: str, source: str) -> None:
        prepared_sources[submission_id] = source

    try:
        prepared = prepare_document_cache(
            load_handoff_bundle(args.handoff_root),
            load_stage_plan(args.stage_plan),
            args.cache_root,
            UpstageDocumentExtractor(**kwargs),
            result_observer=record_source,
        )
    except (DocumentCachePreparationError, HandoffError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    for submission_id in prepared:
        print(
            f"prepared_submission_id={submission_id} "
            f"source={prepared_sources[submission_id]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
