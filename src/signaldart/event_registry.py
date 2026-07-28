"""
CB 사건 registry: 최초·정정 사건 연결, event_id 생성, snapshot history, 365일 집계, 철회·취소 상태.

책임 (docs/spec.md 23.4):
- 최초·정정 사건 연결
- event_id 생성
- snapshot history
- 최근 365일 사건 집계
- 철회·취소 상태

F1~F5 임계값 판정과 review_priority/data_quality 분류는 signal_engine.py의 책임이다.
이 파일은 "사건이 몇 개인지, 어떤 snapshot들로 구성됐는지"만 계산한다.

EventRegistry/MatchResult는 schemas.py(D.1~D.8)에 없는 타입이라 이 파일 안에서만 정의한다
(docs/spec.md 23.1 models.py 목록에는 있지만, 팀원2 파일이 직접 참조하지 않는 내부 작업
상태이므로 공유 스키마를 건드리지 않기로 결정함 — 2026-07-28 확인).
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, List, Optional, Set

from signaldart.schemas import CBEvent, CBSubmissionSnapshot, DisclosureSummary

_UNMATCHED_CORRECTION = "UNMATCHED_CORRECTION"

# docs/spec.md 13.2, 14.5: 철회/취소로 판단할 원문 보고서명 키워드
_WITHDRAWAL_KEYWORDS = ("철회",)
_CANCELLATION_KEYWORDS = ("취소",)


@dataclass
class MatchResult:
    """match_or_create_event의 결과.

    event_id는 매칭/생성에 성공했을 때만 채워진다. warning_code가 있으면 event_id는 None이며
    (docs/spec.md 13.5), 이 경우 호출부는 diff를 추정하지 말고 PARTIAL/UNMATCHED_CORRECTION으로
    기록해야 한다.
    """

    event_id: Optional[str]
    is_new_event: bool
    already_processed: bool = False
    warning_code: Optional[str] = None


@dataclass
class EventRegistry:
    """event_registry.py가 실행 중 들고 있는 작업 상태 (docs/spec.md 20.1, 20.2).

    실제 저장은 state/events.jsonl로 이뤄지지만, 그 직렬화 형식과 이 클래스를 1:1로 맞출
    필요는 없다 — 이 클래스는 이 모듈의 순수 함수들이 상태를 어디에도 전역으로 두지 않고
    주고받기 위한 그릇이다.
    """

    events: Dict[str, CBEvent] = field(default_factory=dict)
    snapshot_history: Dict[str, List[CBSubmissionSnapshot]] = field(default_factory=dict)
    processed_rcept_nos: Set[str] = field(default_factory=set)
    rcept_no_to_event_id: Dict[str, str] = field(default_factory=dict)
    # F1 365일 집계 기준일: 사건의 원 이사회결의일(없으면 최초접수일). docs/spec.md 16.1, 10.3
    event_occurred_on: Dict[str, str] = field(default_factory=dict)


def _normalize_bond_round(bond_round: Optional[str]) -> str:
    return (bond_round or "").strip() or "unknown"


def _build_event_id(submission: DisclosureSummary, snapshot: CBSubmissionSnapshot) -> str:
    """docs/spec.md 10.3 권장 형식: CB-{corp_code}-{board_decision_date}-{bond_round_normalized}.

    필드가 부족하면(이사회결의일 또는 사채회차 결측) 최초 접수번호 뒷자리를 덧붙여 충돌을 줄인다.
    """
    board_decision_date = snapshot.board_decision_date or "unknown-date"
    bond_round = _normalize_bond_round(snapshot.bond_round)
    event_id = f"CB-{submission.corp_code}-{board_decision_date}-{bond_round}"
    if board_decision_date == "unknown-date" or bond_round == "unknown":
        event_id = f"{event_id}-{submission.submission_id[-6:]}"
    return event_id


def _has_stable_identifying_fields(snapshot: CBSubmissionSnapshot) -> bool:
    return snapshot.board_decision_date is not None or snapshot.bond_round is not None


def _stable_fields_match(new: CBSubmissionSnapshot, existing: CBSubmissionSnapshot) -> bool:
    """docs/spec.md 13.4 step3: 이사회결의일·사채회차가 둘 다 있는 쪽만 비교한다.

    한쪽에 값이 없으면 그 필드는 판단 근거로 쓰지 않는다(불일치로 단정하지 않음) — 이 때문에
    후보가 2개 이상 나올 수 있고, 그 경우는 호출부에서 UNMATCHED_CORRECTION으로 처리된다.
    """
    if new.board_decision_date is not None and existing.board_decision_date is not None:
        if new.board_decision_date != existing.board_decision_date:
            return False
    if new.bond_round is not None and existing.bond_round is not None:
        if new.bond_round != existing.bond_round:
            return False
    return True


def _find_candidate_event_ids(
    registry: EventRegistry, corp_code: str, snapshot: CBSubmissionSnapshot
) -> List[str]:
    candidates = []
    for event_id, event in registry.events.items():
        if event.corp_code != corp_code:
            continue
        history = registry.snapshot_history.get(event_id, [])
        if not history:
            continue
        if _stable_fields_match(snapshot, history[-1]):
            candidates.append(event_id)
    return candidates


def match_or_create_event(
    submission: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    registry: EventRegistry,
) -> MatchResult:
    """최초공시는 새 event_id를 만들고, 정정·철회 공시는 기존 사건에 연결한다
    (docs/spec.md 13.3, 13.4, 13.5, 20.3).

    docs/spec.md 23.4는 (submission, registry) 2개 인자로 인터페이스를 요약하지만, 13.4가
    요구하는 이사회결의일·사채회차 비교에는 CBSubmissionSnapshot이 필요해 snapshot 인자를
    추가했다. 최초공시일 때는 이 함수가 CBEvent 골격을 만들어 registry에 등록까지 한다 —
    original_rcept_no/latest_rcept_no가 CBEvent의 필수(기본값 없는) 필드라 생성 시점에
    확정해야 하기 때문이다. 실제 snapshot 반영은 apply_snapshot이 담당한다.
    """
    if submission.submission_id in registry.processed_rcept_nos:
        return MatchResult(
            event_id=registry.rcept_no_to_event_id.get(submission.submission_id),
            is_new_event=False,
            already_processed=True,
        )

    if not submission.is_correction:
        event_id = _build_event_id(submission, snapshot)
        if event_id in registry.events:
            raise ValueError(
                "최초공시인데 이미 존재하는 event_id와 충돌합니다: "
                f"{event_id!r} (submission_id={submission.submission_id!r})"
            )
        registry.events[event_id] = CBEvent(
            event_id=event_id,
            corp_code=submission.corp_code,
            original_rcept_no=submission.submission_id,
            latest_rcept_no=submission.submission_id,
        )
        return MatchResult(event_id=event_id, is_new_event=True)

    # 정정·철회 처리 (13.4, 13.5 자동 연결 금지 조건)
    if not _has_stable_identifying_fields(snapshot):
        return MatchResult(event_id=None, is_new_event=False, warning_code=_UNMATCHED_CORRECTION)

    candidates = _find_candidate_event_ids(registry, submission.corp_code, snapshot)
    if len(candidates) != 1:
        return MatchResult(event_id=None, is_new_event=False, warning_code=_UNMATCHED_CORRECTION)

    return MatchResult(event_id=candidates[0], is_new_event=False)


def apply_snapshot(
    event: CBEvent,
    snapshot: CBSubmissionSnapshot,
    submission: DisclosureSummary,
    registry: EventRegistry,
) -> CBEvent:
    """새 snapshot을 사건에 반영하고, registry의 snapshot history를 시간순으로 갱신한다
    (docs/spec.md 13.3, 13.4, 14.5, 20.2, 20.3).

    docs/spec.md 23.4는 (event, snapshot) 2개 인자만 명시하지만, 철회·취소 상태 판정에는
    원문 보고서명(DisclosureSummary.raw_report_name)이 필요하고 snapshot history는
    registry가 보관하므로 submission과 registry 인자를 추가했다.

    같은 rcept_no가 다시 들어오면 아무 것도 바꾸지 않는다(멱등성, 20.3).
    """
    if event is None:
        raise ValueError(
            "event가 None입니다. match_or_create_event가 warning_code를 반환했을 때는 "
            "(예: UNMATCHED_CORRECTION) apply_snapshot을 호출하면 안 됩니다."
        )
    if event.corp_code != submission.corp_code:
        raise ValueError(
            f"event.corp_code({event.corp_code!r})와 submission.corp_code"
            f"({submission.corp_code!r})가 다릅니다 — 잘못된 짝일 가능성이 있습니다."
        )

    if submission.submission_id in registry.processed_rcept_nos:
        return event

    is_first_submission = len(event.submission_ids) == 0
    event.submission_ids.append(submission.submission_id)
    event.latest_rcept_no = submission.submission_id
    if not is_first_submission:
        event.correction_count += 1

    if any(keyword in submission.raw_report_name for keyword in _WITHDRAWAL_KEYWORDS):
        event.status = "WITHDRAWN"
    elif any(keyword in submission.raw_report_name for keyword in _CANCELLATION_KEYWORDS):
        event.status = "CANCELLED"

    registry.snapshot_history.setdefault(event.event_id, []).append(snapshot)
    registry.events[event.event_id] = event
    registry.processed_rcept_nos.add(submission.submission_id)
    registry.rcept_no_to_event_id[submission.submission_id] = event.event_id

    if is_first_submission:
        registry.event_occurred_on[event.event_id] = (
            snapshot.board_decision_date or submission.receipt_date
        )

    return event


def count_cb_events(
    corp_code: str, as_of_date: date, registry: EventRegistry, days: int = 365
) -> int:
    """현재 사건을 포함해 최근 `days`일 안에 발생한 서로 다른 CB event_id 수를 센다
    (docs/spec.md 16.1). 정정 제출은 event_occurred_on을 바꾸지 않으므로 별도 사건으로
    세지 않는다는 규칙을 자연히 만족한다.

    docs/spec.md 23.4는 registry 인자를 생략했지만, 모듈 전역 상태를 두지 않고 순수 함수로
    유지하기 위해 registry를 명시적으로 받는다.
    """
    window_start_ordinal = as_of_date.toordinal() - days
    as_of_ordinal = as_of_date.toordinal()

    count = 0
    for event_id, occurred_on in registry.event_occurred_on.items():
        event = registry.events.get(event_id)
        if event is None or event.corp_code != corp_code:
            continue
        occurred_ordinal = datetime.strptime(occurred_on, "%Y-%m-%d").date().toordinal()
        if window_start_ordinal <= occurred_ordinal <= as_of_ordinal:
            count += 1
    return count
