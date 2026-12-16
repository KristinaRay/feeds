from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langfuse.experiment import Evaluation

from app import eval
from app.config import Settings


def test_experiment_scores_legacy_and_new_items_with_current_rubric(monkeypatch):
    stale = {"judge": 0.123, "pipeline_success": 0, "source_coverage": 0}
    items = [
        SimpleNamespace(id="both-sources", input={}, expected_output=stale),
        SimpleNamespace(id="generated", input={"name": "text-only"}, expected_output=stale),
    ]
    dataset = Mock(items=items)
    client = Mock()
    client.get_dataset.return_value = dataset
    client.create_dataset_item.side_effect = lambda **kw: items.append(SimpleNamespace(**kw))
    monkeypatch.setattr(eval, "get_langfuse", lambda _: client)

    original = eval.evaluate_review

    def changed_rubric(**kwargs):
        return replace(original(**kwargs), judge=0.25, pipeline_success=0.5, source_coverage=0.75)

    monkeypatch.setattr(eval, "evaluate_review", changed_rubric)
    eval.publish_dataset(Settings(version_tag="abc"), evaluated_at="2026-12-16T00:00:00Z")
    callbacks = dataset.run_experiment.call_args.kwargs
    (evaluator,) = callbacks["evaluators"]
    assert len(items) == len(eval.EVAL_CASES)
    for item in items:
        output = callbacks["task"](item=item)
        assert output == {"judge": 0.25, "pipeline_success": 0.5, "source_coverage": 0.75}
        result = evaluator(input=item.input, output=output, expected_output=item.expected_output)
        assert isinstance(result, Evaluation)
        assert (result.name, result.value) == ("judge", 0.25)

    for item in items[2:]:
        case = next(case for case in eval.EVAL_CASES if case.name == item.id)
        assert item.expected_output == {
            "judge": case.expected_judge,
            "pipeline_success": case.expected_success,
            "source_coverage": case.expected_coverage,
        }


def test_local_legacy_task_uses_name_and_ignores_stale_scores():
    item = {"input": {"name": "ungrounded-answer"}, "expected_output": {"judge": 1}}
    assert eval._task(item=item)["judge"] == pytest.approx(8 / 9)


def test_stable_id_takes_precedence_over_legacy_input():
    item = {"id": "empty", "input": {"name": "both-sources"}, "expected_output": {"judge": 1}}
    assert eval._task(item=item)["judge"] == 0


def test_evaluator_uses_output_not_expectations():
    result = eval._judge_evaluator(input={}, output={"judge": 0.0}, expected_output={"judge": 1})
    assert isinstance(result, Evaluation)
    assert result.value == 0


def test_unknown_item_does_not_publish_fabricated_scores():
    output = eval._task(item={"id": "retired", "expected_output": {"judge": 1}})
    assert eval._judge_evaluator(input={}, output=output, expected_output={"judge": 1}) == []


def test_dataset_sdk_failure_is_optional(monkeypatch, caplog):
    client = Mock()
    client.get_dataset.side_effect = Exception("offline")
    monkeypatch.setattr(eval, "get_langfuse", lambda _: client)
    eval.publish_dataset(Settings(version_tag="abc"), evaluated_at="2026-12-16T00:00:00Z")
    assert "eval_dataset_publish_failed" in caplog.text
