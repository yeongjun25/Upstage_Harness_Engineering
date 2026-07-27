"""
SignalDART 데이터 스키마

기획서 부록 D (D.1 ~ D.8)를 그대로 파이썬 클래스로 옮긴 파일입니다.
이 파일은 "우리가 주고받을 데이터의 모양"만 정의합니다.
실제로 API를 부르거나 계산을 하는 코드는 여기 넣지 않습니다.

- 팀원 1(수집 트랙)은 D.1 ~ D.4, D.6을 채워서 만들어냅니다.
- 팀원 2(분석 트랙)은 그 데이터를 받아서 D.5, D.7, D.8을 만들어냅니다.
"""

from dataclasses import dataclass, field
from typing import Optional, List, Dict


# ============================================================
# D.1  DisclosureSummary
# 공시검색 API에서 받은, "오늘 새로 접수된 공시 한 건"을 담는 상자
# ============================================================
@dataclass
class DisclosureSummary:
    submission_id: str          # DART의 rcept_no. 예: "20260710000002"
    corp_code: str               # 8자리 기업 고유번호
    corp_name: str                # 기업명 (표시용)
    receipt_date: str             # 접수일. 예: "2026-07-10"
    raw_report_name: str          # DART가 준 원래 이름. 예: "[기재정정]전환사채권발행결정"
    is_correction: bool           # 정정공시인지 여부


# ============================================================
# D.2  CBSubmissionSnapshot
# 전환사채권 발행결정 API에서 받은 "제출 버전 한 개"의 상세 내용
# ============================================================
@dataclass
class CBSubmissionSnapshot:
    submission_id: str
    corp_code: str
    bond_round: Optional[str] = None            # 사채 회차
    amount_krw: Optional[int] = None             # 권면총액 (원 단위)
    payment_date: Optional[str] = None            # 납입일
    maturity_date: Optional[str] = None            # 만기일
    conversion_price_krw: Optional[int] = None       # 전환가액
    conversion_start_date: Optional[str] = None       # 전환청구 시작일
    conversion_end_date: Optional[str] = None          # 전환청구 종료일
    counterparty_entity: Optional[str] = None            # 발행 대상
    board_decision_date: Optional[str] = None              # 이사회결의일

    # 목적별 조달 금액 (자금 사용목적)
    use_of_proceeds: Dict[str, int] = field(default_factory=dict)
    # 예: {"operating_krw": 7000000000, "debt_repayment_krw": 3000000000}


# ============================================================
# D.3  CBEvent
# "실제 사건" 하나. 최초공시 + 그 정정공시들을 전부 하나로 묶은 것.
# ============================================================
@dataclass
class CBEvent:
    event_id: str                       # 우리가 만드는 내부 ID
    corp_code: str
    original_rcept_no: str              # 최초 접수번호
    latest_rcept_no: str                 # 가장 최근(최신) 접수번호
    submission_ids: List[str] = field(default_factory=list)  # 이 사건에 속한 모든 버전
    correction_count: int = 0             # 정정 몇 번 있었는지
    status: str = "ACTIVE"                 # ACTIVE / WITHDRAWN 등


# ============================================================
# D.4  FinancialSnapshot
# 공시 시점 기준으로 "그때 확인 가능했던 가장 최신 재무제표"
# ============================================================
@dataclass
class FinancialSnapshot:
    corp_code: str
    as_of_filing_date: str          # 이 재무제표를 적용하는 공시일
    financial_rcept_no: str          # 재무제표 자체의 접수번호
    fs_div: str                       # "CFS"(연결) 또는 "OFS"(별도)

    total_assets: Optional[int] = None
    total_liabilities: Optional[int] = None
    total_equity: Optional[int] = None
    operating_cash_flow_current: Optional[int] = None   # 당기 누적 OCF
    operating_cash_flow_prior: Optional[int] = None       # 전기 동일기간 누적 OCF

    warnings: List[str] = field(default_factory=list)


# ============================================================
# D.5  AnalysisResult
# 신호 계산이 끝난 뒤 최종 결과. (팀원 2가 만들어냄)
# ============================================================
@dataclass
class SignalResult:
    code: str                    # "F1", "F2" 등
    evaluation_status: str        # "triggered" / "not_triggered" / "not_evaluated"
    value: Optional[float] = None
    threshold: Optional[float] = None
    evidence_ids: List[str] = field(default_factory=list)


@dataclass
class AnalysisResult:
    event_id: str
    review_priority: str          # INFO / WATCH / REVIEW / PRIORITY_REVIEW
    data_quality: str              # COMPLETE / PARTIAL / FAILED
    signals: List[SignalResult] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


# ============================================================
# D.6  CorrectionChangeVector
# 정정 전후 무엇이 바뀌었는지, 항목별로 참/거짓만 기록
# ============================================================
@dataclass
class CorrectionChangeVector:
    event_id: str
    from_submission_id: str
    to_submission_id: str

    amount_changed: bool = False
    schedule_changed: bool = False
    purpose_changed: bool = False
    maturity_or_option_changed: bool = False
    counterparty_entity_changed: bool = False
    counterparty_metadata_changed: bool = False
    collateral_changed: bool = False

    changed_dimension_count: int = 0
    evidence_ids: List[str] = field(default_factory=list)


# ============================================================
# D.7  PortfolioMetric  /  D.8  PortfolioAnalysis
# 8개 기업 전체를 모아서 집계한 결과 (분석 인사이트용)
# ============================================================
@dataclass
class PortfolioMetric:
    run_id: str
    scope: str                   # 예: "watchlist_8_companies"
    metric_code: str              # 예: "submission_overcount_rate_pct"
    count: Optional[int] = None
    denominator: Optional[int] = None
    rate_pct: Optional[float] = None
    event_ids: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)


@dataclass
class PortfolioAnalysis:
    run_id: str
    scope: str
    company_count: int
    query_start_date: str
    query_end_date: str

    submission_count: Optional[int] = None
    event_count: Optional[int] = None
    events_with_correction: Optional[int] = None

    metrics: List[PortfolioMetric] = field(default_factory=list)
    representative_event_ids: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)