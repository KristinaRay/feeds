import re
from dataclasses import dataclass

RUBRIC_VERSION = 1

_PLACEHOLDERS = frozenset(
    {
        "n/a",
        "na",
        "none",
        "unknown",
        "null",
        "placeholder",
        "lorem ipsum",
        "todo",
        "tbd",
        "not available",
        "no answer",
    }
)
_STOPWORDS = frozenset(
    {
        "this",
        "that",
        "with",
        "from",
        "have",
        "were",
        "they",
        "their",
        "about",
        "which",
        "would",
        "could",
        "there",
        "these",
        "those",
        "into",
        "only",
        "also",
        "been",
        "more",
        "than",
        "then",
        "them",
        "your",
        "what",
        "when",
        "where",
        "review",
        "reviews",
    }
)
_TOKEN = re.compile(r"[a-z0-9]{4,}")
_SENTIMENTS = frozenset({"positive", "negative", "mixed"})


@dataclass(frozen=True)
class RubricResult:
    judge: float
    pipeline_success: float
    failed_acceptance: list[str]
    source_coverage: float


def source_coverage(text_count: int, video_count: int) -> float:
    text_ok = text_count > 0
    video_ok = video_count > 0
    if text_ok and video_ok:
        return 1.0
    if text_ok or video_ok:
        return 0.5
    return 0.0


def _placeholder(text: str) -> bool:
    stripped = text.strip().lower()
    return not stripped or stripped in _PLACEHOLDERS


def _tokens(text: str) -> set[str]:
    return {token for token in _TOKEN.findall(text.lower()) if token not in _STOPWORDS}


def _grounded(candidate: str, context: str) -> bool:
    if not context.strip():
        return False
    shared = _tokens(candidate) & _tokens(context)
    return len(shared) >= 2


def evaluate_review(
    *,
    text_count: int,
    video_count: int,
    sentiment: str | None,
    overall_review: str,
    themes: list[str] | None,
    pros: list[str] | None,
    cons: list[str] | None,
    question: str | None,
    answer: str | None,
    context: str,
) -> RubricResult:
    """Score one review. pipeline_success ignores the coverage check."""
    coverage = source_coverage(text_count, video_count)
    review = overall_review or ""
    sentiment_value = (sentiment or "").strip().lower()
    checks: dict[str, float] = {
        "coverage": 1.0 if coverage > 0 else 0.0,
        "sentiment": 1.0 if sentiment_value in _SENTIMENTS else 0.0,
        "review_length": 1.0 if len(review.strip()) >= 80 else 0.0,
        "required_fields": 1.0
        if (
            review.strip()
            and sentiment_value in _SENTIMENTS
            and isinstance(themes, list)
            and isinstance(pros, list)
            and isinstance(cons, list)
        )
        else 0.0,
        "review_placeholder": 0.0 if _placeholder(review) else 1.0,
        "review_grounded": 1.0 if _grounded(review, context) else 0.0,
    }
    asked = bool((question or "").strip())
    if asked:
        reply = answer or ""
        checks["answer_length"] = 1.0 if len(reply.strip()) >= 40 else 0.0
        checks["answer_placeholder"] = 0.0 if _placeholder(reply) else 1.0
        checks["answer_grounded"] = 1.0 if _grounded(reply, context) else 0.0

    judge = sum(checks.values()) / len(checks)
    failed = [name for name, value in checks.items() if name != "coverage" and value < 1]
    return RubricResult(
        judge=judge,
        pipeline_success=0.0 if failed else 1.0,
        failed_acceptance=failed,
        source_coverage=coverage,
    )


def trace_scores(
    *,
    rubric: RubricResult,
    degraded_sources: list[str],
    thrown_steps: list[str],
    latency_seconds: float,
) -> list[tuple[str, float, str | None]]:
    failed = ",".join(rubric.failed_acceptance) or None
    return [
        ("execution_status", 0.0 if thrown_steps else 1.0, ",".join(thrown_steps) or None),
        (
            "degradation_status",
            1.0 if degraded_sources else 0.0,
            ",".join(degraded_sources) or None,
        ),
        ("pipeline_success", rubric.pipeline_success, failed),
        ("source_coverage", rubric.source_coverage, None),
        ("latency_seconds", latency_seconds, None),
        ("judge", rubric.judge, None),
    ]
