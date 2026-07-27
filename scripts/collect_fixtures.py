"""Explicit, opt-in OpenDART fixture collector.

The normal project workflow is Replay-only.  This entry point does nothing
unless a caller deliberately supplies an API key and a client factory; tests
always inject a fake client/session and never perform network I/O.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date
from pathlib import Path
from typing import Callable

from signaldart.dart_client import ArchiveEntry, DartClient, FixtureCollector


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Capture immutable OpenDART Replay fixtures")
    parser.add_argument("--corp-code", required=True)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--api-key-env", default="OPENDART_API_KEY")
    return parser


def main(args: argparse.Namespace, *, client_factory: Callable[[str], DartClient | None] | None = None) -> int:
    api_key = os.environ.get(args.api_key_env)
    if not api_key:
        return 2
    # A transport must be supplied by the explicit operator/integration layer.
    # This keeps this repository's default execution fully offline.
    if client_factory is None:
        return 2
    client = client_factory(api_key)
    if client is None:
        return 2
    collector = FixtureCollector()
    entries: list[ArchiveEntry] = []
    for index, response in enumerate(client.fetch_disclosure_pages(args.corp_code, args.start, args.end), start=1):
        entries.append(collector.archive_json(response, args.output_dir / f"list_page_{index:03d}.json"))
    manifest = {
        "source": "OpenDART",
        "corp_code": args.corp_code,
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "entries": collector.manifest_entries(entries),
    }
    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(build_parser().parse_args()))
