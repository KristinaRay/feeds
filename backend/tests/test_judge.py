from app.observability.judge import RUBRIC_VERSION, evaluate_review

CONTEXT = "The aurora lamp casts a warm glow and the battery lasts through dinner."
REVIEW = (
    "Owners say the aurora lamp casts a warm glow and the battery lasts through dinner "
    "without dimming, which makes it easy to recommend."
)
GROUNDED_ANSWER = (
    "The battery lasts through dinner and the aurora lamp keeps a warm glow for guests."
)
UNGROUNDED_ANSWER = (
    "Completely unrelated quartz sculpture sits outdoors beside a marble fountain daily."
)


def _review(**overrides: object) -> dict:
    base = {
        "text_count": 2,
        "video_count": 1,
        "sentiment": "mixed",
        "overall_review": REVIEW,
        "themes": ["glow"],
        "pros": ["battery"],
        "cons": ["dimming"],
        "question": None,
        "answer": None,
        "context": CONTEXT,
    }
    base.update(overrides)
    return base


def test_rubric_version_is_one():
    assert RUBRIC_VERSION == 1


def test_both_sources_pass():
    result = evaluate_review(**_review())
    assert result.source_coverage == 1
    assert result.judge == 1
    assert result.pipeline_success == 1
    assert result.failed_acceptance == []


def test_text_only_keeps_coverage_score_and_passes_judge():
    result = evaluate_review(**_review(text_count=1, video_count=0))
    assert result.source_coverage == 0.5
    assert result.judge == 1
    assert result.pipeline_success == 1


def test_empty_review_fails_every_check():
    result = evaluate_review(
        **_review(
            text_count=0,
            video_count=0,
            sentiment="",
            overall_review="",
            themes=[],
            pros=[],
            cons=[],
            context="",
        )
    )
    assert result.source_coverage == 0
    assert result.judge == 0
    assert result.pipeline_success == 0


def test_ungrounded_answer_scores_eight_ninths():
    result = evaluate_review(
        **_review(question="How long does the battery last?", answer=UNGROUNDED_ANSWER)
    )
    assert result.judge == 8 / 9
    assert result.pipeline_success == 0
    assert result.failed_acceptance == ["answer_grounded"]


def test_grounded_answer_passes():
    result = evaluate_review(
        **_review(question="How long does the battery last?", answer=GROUNDED_ANSWER)
    )
    assert result.judge == 1
    assert result.pipeline_success == 1


def test_short_review_fails_length_only_among_acceptance():
    result = evaluate_review(**_review(overall_review="The aurora lamp casts a warm glow."))
    assert "review_length" in result.failed_acceptance
    assert result.pipeline_success == 0


def test_placeholder_review_fails():
    result = evaluate_review(**_review(overall_review="n/a"))
    assert "review_placeholder" in result.failed_acceptance
    assert result.pipeline_success == 0
