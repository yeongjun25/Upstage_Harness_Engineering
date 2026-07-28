from pathlib import Path

from signaldart.handoff_adapter import load_stage_plan


ROOT = Path(__file__).parents[1]


def test_real_snapshot_plan_has_exactly_42_structured_submissions() -> None:
    plan = load_stage_plan(
        ROOT
        / "config/replay-stages/watchlist-8-snapshot-20260728.yaml"
    )
    assert len(plan.stages) == 1
    assert len(plan.stages[0].visible_submission_ids) == 42
    assert plan.document_backed_submission_ids == ()
    assert plan.correction_links == ()


def test_real_correction_plan_is_cumulative_and_source_linked() -> None:
    plan = load_stage_plan(
        ROOT
        / "config/replay-stages/"
        "watchlist-8-correction-replay-20260728.yaml"
    )
    assert [stage.name for stage in plan.stages] == ["T1", "T2"]
    assert len(plan.stages[0].visible_submission_ids) == 1
    assert len(plan.stages[1].visible_submission_ids) == 5
    assert (
        plan.correction_links[0].original_submission_id
        == "20260526000523"
    )
    assert plan.document_backed_submission_ids == (
        "20260526000523",
        "20260602000430",
        "20260619000567",
        "20260623000426",
    )
