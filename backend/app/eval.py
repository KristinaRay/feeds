"""Score checked-in review summaries and publish one Langfuse dataset run."""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.config import Settings, get_settings
from app.observability.judge import RUBRIC_VERSION, RubricResult, evaluate_review
from app.observability.langfuse import get_langfuse

if TYPE_CHECKING:
    from langfuse.experiment import Evaluation

logger = logging.getLogger(__name__)

DATASET_NAME = "proofly-reviews"
DATASET_REVISION = 1

_CONTEXT = "The aurora lamp casts a warm glow and the battery lasts through dinner."
_REVIEW = (
    "Owners say the aurora lamp casts a warm glow and the battery lasts through dinner "
    "without dimming, which makes it easy to recommend."
)
_GROUNDED_ANSWER = (
    "The battery lasts through dinner and the aurora lamp keeps a warm glow for guests."
)
_UNGROUNDED_ANSWER = (
    "Completely unrelated quartz sculpture sits outdoors beside a marble fountain daily."
)


@dataclass(frozen=True)
class EvalCase:
    name: str
    text_count: int
    video_count: int
    sentiment: str
    overall_review: str
    themes: list[str]
    pros: list[str]
    cons: list[str]
    question: str | None
    answer: str | None
    context: str
    expected_coverage: float
    expected_judge: float
    expected_success: float

    def score(self) -> RubricResult:
        return evaluate_review(
            text_count=self.text_count,
            video_count=self.video_count,
            sentiment=self.sentiment,
            overall_review=self.overall_review,
            themes=self.themes,
            pros=self.pros,
            cons=self.cons,
            question=self.question,
            answer=self.answer,
            context=self.context,
        )


def _case(name: str, **kwargs: Any) -> EvalCase:
    base: dict[str, Any] = {
        "text_count": 2,
        "video_count": 1,
        "sentiment": "mixed",
        "overall_review": _REVIEW,
        "themes": ["glow"],
        "pros": ["battery"],
        "cons": ["dimming"],
        "question": None,
        "answer": None,
        "context": _CONTEXT,
        "expected_coverage": 1.0,
        "expected_judge": 1.0,
        "expected_success": 1.0,
    }
    base.update(kwargs)
    return EvalCase(name=name, **base)


EVAL_CASES: tuple[EvalCase, ...] = (
    _case("both-sources"),
    _case(
        "text-only",
        text_count=1,
        video_count=0,
        sentiment="positive",
        expected_coverage=0.5,
    ),
    _case(
        "empty",
        text_count=0,
        video_count=0,
        sentiment="",
        overall_review="",
        themes=[],
        pros=[],
        cons=[],
        context="",
        expected_coverage=0.0,
        expected_judge=0.0,
        expected_success=0.0,
    ),
    _case(
        "ungrounded-answer",
        question="How long does the battery last?",
        answer=_UNGROUNDED_ANSWER,
        expected_judge=8 / 9,
        expected_success=0.0,
    ),
    _case(
        "grounded-answer",
        question="How long does the battery last?",
        answer=_GROUNDED_ANSWER,
    ),
)


def resolve_version_tag(settings: Settings) -> str:
    if settings.version_tag:
        return settings.version_tag
    root = Path(__file__).resolve().parents[2]
    try:
        output = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=root,
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return output.strip() or "unknown"


def build_run_metadata(settings: Settings, *, evaluated_at: str) -> dict[str, Any]:
    return {
        "application_release": settings.langfuse_release,
        "version_tag": resolve_version_tag(settings),
        "rubric_version": RUBRIC_VERSION,
        "evaluated_at": evaluated_at,
        "dataset_revision": DATASET_REVISION,
    }


def _item_case(item: Any) -> EvalCase | None:
    """Prefer the stable item ID; older items with generated IDs carry input.name."""
    if isinstance(item, dict):
        item_id, payload = item.get("id"), item.get("input")
    else:
        item_id, payload = getattr(item, "id", None), getattr(item, "input", None)
    legacy_name = payload.get("name") if isinstance(payload, dict) else None
    for name in (item_id, legacy_name):
        for case in EVAL_CASES:
            if case.name == name:
                return case
    return None


def _task(*, item: Any, **_kwargs: Any) -> dict[str, float] | None:
    case = _item_case(item)
    if case is None:
        return None
    result = case.score()
    return {
        "judge": result.judge,
        "pipeline_success": result.pipeline_success,
        "source_coverage": result.source_coverage,
    }


def _judge_evaluator(*, output: Any, **_kwargs: Any) -> Evaluation | list[Evaluation]:
    from langfuse.experiment import Evaluation

    if not isinstance(output, dict) or "judge" not in output:
        return []
    return Evaluation(name="judge", value=output["judge"])


def _missing_dataset(exc: BaseException) -> bool:
    code = getattr(exc, "status_code", None)
    if code == 404:
        return True
    text = f"{type(exc).__name__} {exc}".lower()
    return "not found" in text or "notfound" in text


def publish_dataset(settings: Settings, *, evaluated_at: str) -> None:
    client = get_langfuse(settings)
    if client is None:
        return
    try:
        try:
            dataset = client.get_dataset(DATASET_NAME)
        except Exception as exc:
            if not _missing_dataset(exc):
                raise
            client.create_dataset(name=DATASET_NAME)
            dataset = client.get_dataset(DATASET_NAME)
        existing = {case.name for item in dataset.items if (case := _item_case(item)) is not None}
        for case in EVAL_CASES:
            if case.name in existing:
                continue
            client.create_dataset_item(
                dataset_name=DATASET_NAME,
                id=case.name,
                input={
                    "name": case.name,
                    "text_count": case.text_count,
                    "video_count": case.video_count,
                    "question": case.question,
                },
                expected_output={
                    "judge": case.expected_judge,
                    "pipeline_success": case.expected_success,
                    "source_coverage": case.expected_coverage,
                },
            )
        dataset = client.get_dataset(DATASET_NAME)
        dataset.run_experiment(
            name=DATASET_NAME,
            description="Deterministic rubric scores for checked-in review summaries.",
            task=_task,
            evaluators=[_judge_evaluator],
            metadata=build_run_metadata(settings, evaluated_at=evaluated_at),
        )
    except Exception as exc:  # noqa: BLE001 - remote publishing is optional
        logger.warning("eval_dataset_publish_failed", extra={"extra_fields": {"error": str(exc)}})


def main() -> int:
    settings = get_settings()
    evaluated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for case in EVAL_CASES:
        result = case.score()
        print(
            f"{case.name} judge={result.judge:.4f} "
            f"pipeline_success={int(result.pipeline_success)} "
            f"coverage={result.source_coverage}"
        )
    publish_dataset(settings, evaluated_at=evaluated_at)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
