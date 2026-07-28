"""Import one checksum-bound SignalDART handoff ZIP."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from signaldart.handoff_import import (  # noqa: E402
    HandoffImportError,
    import_handoff_zip,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import a verified SignalDART handoff archive"
    )
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--destination-root", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args(argv)

    try:
        result = import_handoff_zip(
            args.archive,
            args.destination_root,
            args.sha256,
        )
    except (HandoffImportError, OSError) as error:
        print(f"error={error}", file=sys.stderr)
        return 2

    print(f"bundle_id={result.bundle_id}")
    print(f"root={result.root}")
    print(f"archive_sha256={result.archive_sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
