"""Render a compact Markdown summary from validated SignalDART CSV outputs."""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path


PORTFOLIO_HEADERS = frozenset(
    {
        "run_id",
        "scope",
        "metric_code",
        "dimension",
        "count",
        "denominator",
        "rate_pct",
        "event_ids",
        "evidence_ids",
        "notes",
    }
)
SIGNAL_HEADERS = frozenset(
    {
        "run_id",
        "corp_code",
        "corp_name",
        "event_id",
        "latest_rcept_no",
        "filing_date",
        "review_priority",
        "data_quality",
        "triggered_signals",
        "not_evaluated_signals",
        "warning_codes",
        "financing_amount_krw",
        "financing_to_assets_pct",
        "cb_events_365d",
        "ocf_status",
        "debt_ratio_change_pp",
        "correction_count",
        "evidence_count",
        "not_applicable_signals",
    }
)


def _read_csv(path: Path, required_headers: frozenset[str]) -> list[dict[str, str]]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing regular output file: {path.name}")
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        headers = frozenset(reader.fieldnames or ())
        missing = sorted(required_headers - headers)
        if missing:
            raise ValueError(
                f"{path.name} is missing required headers: {', '.join(missing)}"
            )
        return list(reader)


def _split_pipe(value: str | None) -> tuple[str, ...]:
    return tuple(item for item in (value or "").split("|") if item)


def _markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _event_evidence(
    portfolio_rows: Iterable[dict[str, str]],
) -> dict[str, tuple[str, ...]]:
    evidence: dict[str, set[str]] = {}
    for row in portfolio_rows:
        ids = _split_pipe(row.get("evidence_ids"))
        for event_id in _split_pipe(row.get("event_ids")):
            evidence.setdefault(event_id, set()).update(ids)
    return {
        event_id: tuple(sorted(values))
        for event_id, values in evidence.items()
    }


def render_summary(output_dir: Path) -> str:
    """Render values found in the two CSVs without computing new claims."""

    root = output_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("output directory must be a directory")
    portfolio_path = (root / "portfolio_summary.csv").resolve(strict=True)
    signals_path = (root / "signals.csv").resolve(strict=True)
    if portfolio_path.parent != root or signals_path.parent != root:
        raise ValueError("output files must be direct children of output directory")

    portfolio_rows = _read_csv(portfolio_path, PORTFOLIO_HEADERS)
    signal_rows = _read_csv(signals_path, SIGNAL_HEADERS)
    scope = next((row["scope"] for row in portfolio_rows if row["scope"]), "없음")
    observed_rate = next(
        (
            row["rate_pct"]
            for row in portfolio_rows
            if row["metric_code"] == "submission_overcount_rate_pct"
            and row["rate_pct"]
        ),
        "없음",
    )
    evidence_by_event = _event_evidence(portfolio_rows)

    lines = [
        "# SignalDART Replay 요약",
        "",
        f"- 분석 범위: {_markdown_cell(scope)}",
        f"- 관측된 제출 중복률(%): {_markdown_cell(observed_rate)}",
        "",
        "| 기업 | 이벤트 | 트리거 신호 | 검토 우선순위 | 데이터 품질 | 근거 ID |",
        "|---|---|---|---|---|---|",
    ]
    for row in signal_rows:
        evidence_ids = evidence_by_event.get(row["event_id"], ())
        lines.append(
            "| "
            + " | ".join(
                _markdown_cell(value or "없음")
                for value in (
                    row["corp_name"],
                    row["event_id"],
                    row["triggered_signals"],
                    row["review_priority"],
                    row["data_quality"],
                    ", ".join(evidence_ids),
                )
            )
            + " |"
        )
    if not signal_rows:
        lines.append("| 없음 | 없음 | 없음 | 없음 | 없음 | 없음 |")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render a Markdown summary from one SignalDART output directory"
    )
    parser.add_argument("--output-dir", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        print(render_summary(args.output_dir), end="")
    except SystemExit as error:
        return int(error.code)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
