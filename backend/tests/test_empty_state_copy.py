"""Locked empty-canvas wording. Does not use a real person's name."""

from collections.abc import Callable
from pathlib import Path

UI_PATH = Path(__file__).resolve().parents[2] / "frontend" / "streamlit_app.py"
UI = UI_PATH.read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = UI.index(f"def {name}")
    next_def = UI.index("\ndef ", start + 1)
    return UI[start:next_def]


def test_empty_canvas_copy() -> None:
    canvas = _function("render_empty_results")
    assert "Get a trust-oriented rollup of reviews " in canvas
    assert "before you book, buy, or attend — from a name, photo, or link." in canvas
    assert (
        "Choose <strong>text</strong>, <strong>image</strong>, or <strong>url</strong>, "
    ) in canvas
    assert "optionally ask a question, then <strong>Prove it</strong>." in canvas
    assert "Start with an example" in canvas
    assert "Run example" in canvas
    assert "Try this" not in canvas
    assert "text-transform: uppercase" not in canvas
    assert 'f"{kind} · {input_mode_label(suggestion[\'input_mode\'])}"' in canvas


def test_home_subtitle_and_sidebar_labels() -> None:
    assert "Reviews from the web and video, in one summary" in UI
    assert "text-transform: none" in UI
    sidebar = UI.split("with st.sidebar:", 1)[1]
    assert '"Search by"' in sidebar
    assert "format_func=input_mode_label" in sidebar
    assert '["text", "image", "url"]' in sidebar
    assert '"Photo"' in sidebar
    assert '"Words in the photo (optional)"' in sidebar
    assert '"Question (optional)"' in sidebar
    assert '"Prove it"' in sidebar


def test_example_blurbs_and_mode_labels() -> None:
    suggestions = UI.split("SUGGESTIONS = [", 1)[1].split("]", 1)[0]
    assert "Check whether this stay works for a family trip." in suggestions
    assert "Check whether the wait is worth it." in suggestions
    assert "Check how it compares with the first film." in suggestions
    assert "Text search" not in suggestions
    assert "Paste a" not in suggestions
    assert "image search" not in suggestions

    namespace: dict[str, Callable[[object], str]] = {}
    exec(_function("input_mode_label"), namespace)
    label = namespace["input_mode_label"]
    assert label("text") == "Text"
    assert label("image") == "Photo"
    assert label("url") == "Link"
    assert label("other") == "other"
    assert label(None) == ""
    assert label("") == ""
