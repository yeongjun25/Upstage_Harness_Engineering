from __future__ import annotations

from pathlib import Path
import re
import subprocess

import yaml

from signaldart.output_contracts import OUTPUT_FILENAMES
from signaldart.reporting import DISCLAIMER


ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_tracked_public_text_excludes_concrete_home_paths_and_local_ids() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.split(b"\0")
    binary_suffixes = {
        ".gif",
        ".jpeg",
        ".jpg",
        ".mp4",
        ".pdf",
        ".png",
        ".zip",
    }
    home_patterns = (
        re.compile(
            r"[A-Za-z]:" + r"[\\/]" + "Users" + r"[\\/]"
            + r"[A-Za-z0-9._-]+"
        ),
        re.compile(
            re.escape("/" + "Users" + "/") + r"[A-Za-z0-9._-]+"
        ),
        re.compile(
            re.escape("/" + "home" + "/") + r"[A-Za-z0-9._-]+"
        ),
    )
    prohibited_identifiers = ("ss" + "020",)
    findings: list[str] = []

    for raw_path in tracked:
        if not raw_path:
            continue
        relative = Path(raw_path.decode("utf-8"))
        if relative.suffix.lower() in binary_suffixes:
            continue
        text = (ROOT / relative).read_text(encoding="utf-8", errors="ignore")
        if any(pattern.search(text) for pattern in home_patterns):
            findings.append(f"{relative.as_posix()}: concrete home path")
        if any(identifier in text for identifier in prohibited_identifiers):
            findings.append(f"{relative.as_posix()}: local identifier")

    assert findings == []


def _skill_frontmatter() -> tuple[dict[str, object], str]:
    text = _read("SKILL.md")
    assert text.startswith("---\n")
    _, raw_frontmatter, body = text.split("---", 2)
    payload = yaml.safe_load(raw_frontmatter)
    assert isinstance(payload, dict)
    return payload, body


def test_skill_contract_is_replay_only_and_has_an_exact_execution_surface() -> None:
    frontmatter, skill = _skill_frontmatter()

    assert frontmatter["name"] == "signaldart-cb-monitor"
    assert str(frontmatter["description"]).startswith("Use when")
    assert "Replay" in str(frontmatter["description"])
    assert all(name in skill for name in OUTPUT_FILENAMES)
    assert all(code in skill for code in ("F1", "F2", "F3", "F4", "F5"))
    assert all(
        value in skill
        for value in (
            "INFO",
            "WATCH",
            "REVIEW",
            "PRIORITY_REVIEW",
            "COMPLETE",
            "PARTIAL",
            "FAILED",
        )
    )
    assert "--case-id" in skill
    assert "--stage" in skill
    assert "--reset-state" in skill
    assert "--mode live" not in skill
    assert "예약 실행을 지원합니다" not in skill
    assert "OPENDART_API_KEY" in skill
    assert "collector" in skill.lower()
    assert "state/replay/<case_id>/agent_state.json" in skill
    assert "state/cache/" in skill
    assert DISCLAIMER in skill


def test_agent_contract_preserves_reasoning_and_responsibility_boundaries() -> None:
    agents = _read("AGENTS.md")

    assert "Agent → SignalDART Skill → Python Runner" in agents
    assert "직전 snapshot" in agents
    assert "미래정보" in agents
    assert "CFS" in agents and "OFS" in agents
    assert "동일 누적기간" in agents
    assert "null" in agents
    assert "review_priority" in agents and "data_quality" in agents
    assert "evidence" in agents
    assert "pilot_8_corrections" in agents
    assert "watchlist_8_companies" in agents
    assert "사람이 최종 판단" in agents
    assert "OPENDART_API_KEY" in agents and "collector" in agents.lower()
    assert "--mode live" not in agents


def test_readme_documents_honest_offline_and_real_fixture_workflows() -> None:
    readme = _read("README.md")

    assert readme.count("python scripts/run_agent.py") >= 3
    assert (
        "python scripts/run_agent.py --case-id <verified-case-id> "
        "--stage T1 --reset-state"
    ) in readme
    assert (
        "python scripts/run_agent.py --case-id <verified-case-id> --stage T2"
    ) in readme
    assert "python scripts/collect_fixtures.py" in readme
    assert "OPENDART_API_KEY" in readme
    assert "collector" in readme.lower()
    assert "prefer_live" in readme
    assert "offline" in readme
    assert "fake" in readme
    assert 'python -m pytest -q -m "not integration"' in readme
    assert "python -m pytest -q -m integration" in readme
    assert "명시적 opt-in" in readme
    assert "Task 15" in readme
    assert "실제 8개 기업" in readme
    assert all(name in readme for name in OUTPUT_FILENAMES)
    assert "state/replay/<case_id>/events.jsonl" in readme
    assert "state/cache/" in readme
    assert "references/sources-and-licenses.md" in readme
    assert "실제 case의 test-only" not in readme
    assert "expected_evidence_claims" in readme
    assert "material_changes" in readme
    assert "expected_changed_dimensions" in readme
    assert "portfolio_counts" in readme
    assert "manifest의 **모든** 접수번호" in readme
    assert "--mode live" not in readme


def test_prd_and_claim_boundary_do_not_create_a_third_rule_set() -> None:
    prd = _read("PRD.md")
    boundary = _read("references/claim-boundary.md")

    assert "정확히 8개" in prd
    assert "전환사채권 발행결정 1종" in prd
    assert "F1~F5" in prd
    assert "Replay-only" in prd
    assert "SignalDART_최종본_데이터분석인사이트반영_8개기업_CB1종_2인개발.md" in prd
    assert "2026-07-28-signaldart-replay-ai-design.md" in prd
    assert all(name in prd for name in OUTPUT_FILENAMES)
    assert "사람이 최종 판단" in prd

    assert "관찰 사실" in boundary
    assert "계산식" in boundary
    assert "투자" in boundary
    assert "부도" in boundary
    assert "주가" in boundary
    assert "법률" in boundary
    assert "전체 시장" in boundary
    assert "pilot_8_corrections" in boundary
    assert "watchlist_8_companies" in boundary
    assert DISCLAIMER in boundary


def test_harness_check_records_only_automated_evidence_and_manual_pending() -> None:
    harness_check = _read("outputs/sample/harness-check.md")

    assert "PENDING" in harness_check
    assert "수동 Harness" in harness_check
    assert "자동 synthetic" in harness_check
    assert (
        "pilot_payment_delay_20230922000345 사례를 T1 시점으로 "
        "SignalDART Replay하고 근거 포함 6개 결과물을 만들어줘."
        in harness_check
    )
    assert "실행 완료" not in harness_check
    assert "수동 검증 PASS" not in harness_check
    assert "투자 판단 경계" in harness_check
