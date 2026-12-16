"""Proofly — text, image, or link → review search → review intelligence."""

import base64
import logging
import os
import re
import uuid
from contextlib import nullcontext
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import streamlit as st
import streamlit.components.v1 as components

from feedback_client import send_feedback
from history_state import SearchHistory

logger = logging.getLogger(__name__)

API_URL = os.getenv("PROOFLY_API_URL", "http://127.0.0.1:8000").rstrip("/")
HISTORY_PATH = Path(
    os.getenv("PROOFLY_HISTORY_PATH") or Path(__file__).resolve().parent / ".search_history.json"
)

CATEGORY_LABELS = {
    "news": "news / facts",
}

SUGGESTIONS = [
    {
        "id": "hotel-text",
        "title": "Harbor Quay Inn",
        "category": "hotel",
        "input_mode": "text",
        "text": "Harbor Quay Inn",
        "url": "",
        "text_hint": "",
        "question": "Is it good for kids?",
        "blurb": "Check whether this stay works for a family trip.",
    },
    {
        "id": "restaurant-url",
        "title": "Blue Finch Bistro",
        "category": "restaurant",
        "input_mode": "url",
        "text": "",
        "url": "https://www.yelp.com/biz/blue-finch-bistro-portland",
        "text_hint": "",
        "question": "Is it worth the wait?",
        "blurb": "Check whether the wait is worth it.",
    },
    {
        "id": "movie-image",
        "title": "Dune: Part Two",
        "category": "movie",
        "input_mode": "image",
        "text": "",
        "url": "",
        "text_hint": "Dune: Part Two",
        "question": "Is it better than the first film?",
        "blurb": "Check how it compares with the first film.",
        "image_title": "DUNE",
        "image_subtitle": "PART TWO",
    },
]

DEFAULT_ACCENT = "#5B5FEA"
SENTIMENT_COLORS = {
    "positive": "#1a7f37",
    "negative": "#cf222e",
    "mixed": "#9a6700",
    "neutral": "#57606a",
}
PROVIDER_STYLE = {
    "tavily": ("Tavily", "#1d4ed8", "#dbeafe"),
    "oriane": ("Oriane", "#6d28d9", "#ede9fe"),
}
KIND_STYLE = {
    "text": ("Text review", "#334155", "#f1f5f9"),
    "video": ("Video", "#0f766e", "#ccfbf1"),
}
DISPLAY_KINDS = {"text", "video"}


def category_label(value: object) -> str:
    text = str(value or "")
    return CATEGORY_LABELS.get(text, text)


def input_mode_label(mode: object) -> str:
    return {"text": "Text", "image": "Photo", "url": "Link"}.get(str(mode or ""), str(mode or ""))


_INVENTED_REVIEWS = {
    "Friendly staff and smooth check-in.",
    "Mixed opinions on pricing versus amenities.",
}


def placeholder_url(url: object) -> bool:
    host = (urlparse(str(url or "")).hostname or "").lower().removeprefix("www.")
    return host == "example.com"


def invented_source(row: dict) -> bool:
    url = str(row.get("url") or "")
    title = str(row.get("title") or "")
    if placeholder_url(url):
        return True
    return title.endswith("— video recap") and "dQw4w9WgXcQ" in url


def real_review(item: dict) -> bool:
    if invented_source(item):
        return False
    return (item.get("text") or "").strip() not in _INVENTED_REVIEWS


def invented_only_sources(data: dict) -> bool:
    rows = data.get("sources") or data.get("combined_results") or []
    sources = [row for row in rows if isinstance(row, dict)]
    return bool(sources) and all(invented_source(row) for row in sources)


def display_rows(data: dict) -> list[dict]:
    """Prefer canonical sources, accepting older history with only display rows."""
    rows = data.get("sources") or data.get("combined_results") or []
    return [
        {
            **row,
            "detail": row.get("snippet") or row.get("detail"),
            "tags": row.get("hashtags") or row.get("tags") or [],
        }
        for row in rows
        if isinstance(row, dict)
        and not invented_source(row)
        and (row.get("kind") or "").lower() in DISPLAY_KINDS
    ]


def summary_for_display(data: dict, rows: list[dict]) -> dict:
    summary = dict(data.get("summary") or {})
    for kind in DISPLAY_KINDS:
        summary[f"{kind}_source_count"] = sum(row["kind"].lower() == kind for row in rows)
    if not rows:
        summary["overall_sentiment"] = "unavailable"
    if not invented_only_sources(data):
        return summary
    label = data.get("query_label") or "this search"
    text = f"No review sources were found for {label}."
    summary.update(
        {
            "overall_review": text,
            "headline": text,
            "themes": [],
            "pros": [],
            "cons": [],
            "top_positive": [],
            "top_negative": [],
            "ai_generated": False,
        }
    )
    return summary


def displayed_fact(value: object, *, kind: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or text == "—":
        return ""
    if kind == "pricing" and (
        text == "From $129 / night" or (text.startswith("Pricing for ") and "not found" in text)
    ):
        return ""
    if kind == "conditions" and (
        text.startswith("Standard terms") or text.startswith("Free cancellation up to 48h")
    ):
        return ""
    return text


def accent_from_data(data: dict) -> str:
    reference = data.get("reference") or {}
    color = reference.get("accent_color")
    if isinstance(color, str) and color.startswith("#") and len(color) >= 4:
        return color
    return DEFAULT_ACCENT


def inject_design_tokens(accent: str) -> None:
    st.markdown(
        f"""
        <style>
        :root {{
            --proofly-accent: {accent};
            --proofly-ink: #0f172a;
            --proofly-muted: #64748b;
            --proofly-border: #e2e8f0;
            --proofly-radius: 12px;
            --proofly-gap: 16px;
        }}
        .proofly-app-subtitle,
        .proofly-empty-copy {{
            color: var(--proofly-muted);
            font-size: 1.05rem;
            line-height: 1.5;
            margin: 0.15rem 0 0;
            max-width: 40rem;
            text-align: left;
        }}
        [data-testid="stMain"] p.proofly-app-subtitle {{
            color: var(--proofly-ink);
            font-size: 1.2rem;
            font-weight: 650;
            line-height: 1.35;
        }}
        [data-testid="stMain"] p.proofly-empty-copy {{
            color: #334155;
            margin-top: 0.45rem;
        }}
        [data-testid="stMain"] p.proofly-empty-copy-secondary {{
            margin-top: 0.35rem;
        }}
        [data-testid="stMain"] p.proofly-empty-kicker {{
            text-align: left;
            color: var(--proofly-ink);
            font-size: 1.05rem;
            font-weight: 700;
            letter-spacing: 0;
            text-transform: none;
            margin: 1.15rem 0 0.15rem;
        }}
        .proofly-hero,
        .proofly-ai-panel,
        .proofly-extractive-panel,
        .proofly-qa,
        .proofly-aside,
        .proofly-stat,
        .proofly-source-card,
        .proofly-point,
        .proofly-fact {{
            box-sizing: border-box;
            margin: 0;
        }}
        .proofly-hero {{
            width: 100%;
            padding: 1.15rem 1.25rem 1rem;
            border: 1px solid var(--proofly-border);
            border-left: 4px solid var(--proofly-accent);
            border-radius: var(--proofly-radius);
            background: #fff;
        }}
        .proofly-hero-title {{
            font-size: 1.55rem;
            font-weight: 750;
            color: var(--proofly-ink);
            margin: 0 0 0.55rem;
            line-height: 1.25;
        }}
        .proofly-hero-meta {{
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            color: var(--proofly-muted);
            font-size: 0.92rem;
            margin: 0;
        }}
        .proofly-chip {{
            display: inline-flex;
            align-items: center;
            margin: 0;
            padding: 4px 10px;
            border-radius: 999px;
            font-size: 12px;
            font-weight: 600;
            line-height: 1.3;
        }}
        .proofly-stats {{
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: var(--proofly-gap);
            width: 100%;
            margin-top: var(--proofly-gap);
        }}
        .proofly-stat {{
            border: 1px solid var(--proofly-border);
            border-top: 4px solid var(--stat, #57606a);
            border-radius: var(--proofly-radius);
            padding: 14px 16px;
            background: #fff;
            min-height: 84px;
        }}
        .proofly-stat-value {{
            font-size: 1.45rem;
            font-weight: 700;
            line-height: 1.2;
            color: var(--stat, #57606a);
        }}
        .proofly-stat-label {{
            margin-top: 4px;
            font-size: 13px;
            color: var(--proofly-muted);
        }}
        .proofly-ai-panel,
        .proofly-extractive-panel,
        .proofly-qa,
        .proofly-aside {{
            border-radius: var(--proofly-radius);
            padding: 1.05rem 1.15rem;
            border: 1px solid var(--proofly-border);
            background: #fff;
        }}
        .proofly-ai-panel {{
            border-color: #d9f99d;
            background: #f7fee7;
        }}
        .proofly-qa {{
            border-left: 4px solid var(--proofly-accent);
            margin-top: 16px;
        }}
        .proofly-kicker {{
            font-size: 0.75rem;
            font-weight: 700;
            letter-spacing: 0.04em;
            text-transform: uppercase;
            color: var(--proofly-muted);
            margin: 0 0 0.35rem;
        }}
        .proofly-panel-title {{
            font-weight: 700;
            font-size: 1.05rem;
            color: var(--proofly-ink);
            margin: 0 0 0.45rem;
        }}
        .proofly-body {{
            line-height: 1.55;
            color: #334155;
            margin: 0;
        }}
        .proofly-note {{
            font-size: 0.75rem;
            color: var(--proofly-muted);
            margin: 0.65rem 0 0;
        }}
        .proofly-points {{
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 12px;
            margin-top: 0.9rem;
        }}
        .proofly-points.single {{
            grid-template-columns: minmax(0, 1fr);
        }}
        .proofly-point {{
            border: 1px solid var(--proofly-border);
            border-radius: 10px;
            padding: 0.75rem 0.85rem;
            background: #fff;
        }}
        .proofly-point-title {{
            font-size: 0.8rem;
            font-weight: 700;
            margin-bottom: 0.35rem;
        }}
        .proofly-point ul {{
            margin: 0;
            padding-left: 1.1rem;
        }}
        .proofly-point li {{
            margin: 0.2rem 0;
            line-height: 1.4;
            color: #334155;
        }}
        .proofly-themes {{
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            margin-top: 0.85rem;
        }}
        .proofly-theme {{
            display: inline-flex;
            align-items: center;
            padding: 5px 12px;
            border-radius: 999px;
            font-size: 13px;
            font-weight: 600;
            color: #3730a3;
            background: #eef2ff;
        }}
        p.proofly-section {{
            margin: 0;
            padding: 0;
            font-size: 1.15rem;
            font-weight: 700;
            line-height: 1.3;
            color: var(--proofly-ink);
        }}
        [data-testid="stColumn"]:has(.proofly-aside)
            > [data-testid="stVerticalBlock"]
            > [data-testid="stElementContainer"]:has(.proofly-aside) {{
            position: sticky;
            top: 16px;
            align-self: flex-start;
            height: fit-content;
        }}
        .proofly-aside h3,
        .proofly-aside p {{
            margin: 0;
        }}
        .proofly-aside-title {{
            font-size: 0.95rem;
            font-weight: 700;
            color: var(--proofly-ink);
            margin-bottom: 0.45rem;
        }}
        .proofly-aside-meta {{
            color: var(--proofly-muted);
            font-size: 0.86rem;
            line-height: 1.45;
            margin-top: 0.35rem;
        }}
        .proofly-rule {{
            border: 0;
            border-top: 1px solid var(--proofly-border);
            margin: 0.85rem 0;
        }}
        .proofly-place-name {{
            font-weight: 700;
            color: var(--proofly-ink);
            margin-top: 0.2rem;
        }}
        .proofly-map {{
            width: 100%;
            border-radius: 10px;
            margin-top: 0.75rem;
            display: block;
            border: 1px solid var(--proofly-border);
        }}
        .proofly-facts {{
            display: grid;
            gap: var(--proofly-gap);
            width: 100%;
        }}
        .proofly-fact {{
            border: 1px solid var(--proofly-border);
            border-radius: var(--proofly-radius);
            padding: 0.85rem 1rem;
            background: #f8fafc;
        }}
        .proofly-fact-label {{
            font-size: 0.75rem;
            font-weight: 700;
            letter-spacing: 0.04em;
            text-transform: uppercase;
            color: var(--proofly-muted);
            margin-bottom: 0.3rem;
        }}
        .proofly-figure {{
            margin: 0;
        }}
        .proofly-figure img {{
            width: 100%;
            display: block;
            border-radius: var(--proofly-radius);
            border: 1px solid var(--proofly-border);
        }}
        .proofly-figure figcaption {{
            color: var(--proofly-muted);
            font-size: 0.85rem;
            margin-top: 6px;
        }}
        .proofly-grid {{
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: var(--proofly-gap);
            align-items: stretch;
            width: 100%;
        }}
        .proofly-stack {{
            display: grid;
            grid-template-columns: minmax(0, 1fr);
            gap: 12px;
            width: 100%;
        }}
        .proofly-source-card {{
            border: 1px solid var(--proofly-border);
            border-radius: var(--proofly-radius);
            padding: 14px;
            background: #fff;
            display: flex;
            flex-direction: column;
            min-width: 0;
            height: 100%;
        }}
        .proofly-badges {{
            display: flex;
            flex-wrap: wrap;
            gap: 6px;
            margin-bottom: 8px;
        }}
        .proofly-badges .proofly-chip,
        .proofly-badges span {{
            margin: 0;
        }}
        .proofly-thumb {{
            width: 100%;
            aspect-ratio: 16 / 9;
            overflow: hidden;
            border-radius: 10px;
            background: #f1f5f9;
            margin: 0 0 10px;
        }}
        .proofly-thumb img {{
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
        }}
        .proofly-card-title {{
            font-size: 16px;
            font-weight: 650;
            line-height: 1.35;
            margin: 0 0 4px;
            color: var(--proofly-ink);
        }}
        .proofly-host,
        .proofly-meta,
        .proofly-comment {{
            font-size: 13px;
            color: var(--proofly-muted);
            line-height: 1.4;
            margin: 0 0 6px;
        }}
        .proofly-favicon {{
            width: 14px;
            height: 14px;
            border-radius: 3px;
            vertical-align: -2px;
            margin-right: 6px;
        }}
        .proofly-detail {{
            font-size: 0.95rem;
            line-height: 1.5;
            color: #334155;
            margin: 0 0 8px;
        }}
        .proofly-card-body {{
            flex: 1;
        }}
        .proofly-tags {{
            display: flex;
            flex-wrap: wrap;
            gap: 6px;
            margin-bottom: 8px;
        }}
        .proofly-link {{
            display: flex;
            align-items: center;
            justify-content: center;
            box-sizing: border-box;
            width: 100%;
            margin-top: auto;
            padding: 0.45rem 0.75rem;
            border-radius: 8px;
            border: 1px solid var(--proofly-border);
            background: #fff;
            color: var(--proofly-ink);
            text-decoration: none;
            font-weight: 600;
            font-size: 0.9rem;
        }}
        .proofly-link:hover {{
            border-color: var(--proofly-accent);
            color: var(--proofly-accent);
        }}
        [data-testid="stMain"] [data-testid="stElementContainer"]:has(
            [data-testid="stButtonGroup"]
        ) {{
            width: 100%;
        }}
        [data-testid="stMain"] [data-testid="stButtonGroup"] {{
            width: 100%;
        }}
        [data-testid="stMain"] [data-testid="stButtonGroup"] [role="radiogroup"] {{
            width: 100%;
            display: flex;
        }}
        [data-testid="stMain"] [data-testid="stButtonGroup"] [role="radio"] {{
            flex: 1 1 0;
        }}
        [data-testid="stSidebar"] button[kind="primary"] {{
            background-color: var(--proofly-accent) !important;
            border-color: var(--proofly-accent) !important;
        }}
        [data-testid="stSidebar"] [data-testid="stButton"] button {{
            width: 100%;
        }}
        [data-testid="stElementContainer"]:has(.proofly-suggest) {{
            display: none;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) {{
            align-items: stretch;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) [data-testid="stColumn"] {{
            display: flex;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) [data-testid="stColumn"]
            > [data-testid="stVerticalBlock"] {{
            flex: 1;
            display: flex;
            flex-direction: column;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) [data-testid="stLayoutWrapper"] {{
            flex: 1;
            display: flex;
            flex-direction: column;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) [data-testid="stLayoutWrapper"]
            > [data-testid="stVerticalBlock"] {{
            flex: 1;
            display: flex;
            flex-direction: column;
        }}
        [data-testid="stHorizontalBlock"]:has(.proofly-suggest) [data-testid="stLayoutWrapper"]
            > [data-testid="stVerticalBlock"]
            > [data-testid="stElementContainer"]:last-child {{
            margin-top: auto;
        }}
        @media (max-width: 900px) {{
            .proofly-stats,
            .proofly-grid,
            .proofly-points,
            .proofly-facts {{
                grid-template-columns: minmax(0, 1fr);
            }}
            [data-testid="stMain"] [data-testid="stHorizontalBlock"] {{
                flex-wrap: wrap;
            }}
            [data-testid="stMain"] [data-testid="stColumn"] {{
                width: 100% !important;
                flex: 1 1 100% !important;
                min-width: 100% !important;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def section_heading(text: str) -> None:
    st.markdown(f'<p class="proofly-section">{escape(text)}</p>', unsafe_allow_html=True)


def stat_row(items: list[tuple[str, str, str]]) -> str:
    cells = []
    for title, value, color in items:
        cells.append(
            f'<div class="proofly-stat" style="--stat:{color}">'
            f'<div class="proofly-stat-value">{escape(str(value))}</div>'
            f'<div class="proofly-stat-label">{escape(title)}</div></div>'
        )
    return f'<div class="proofly-stats">{"".join(cells)}</div>'


def chip(label: str, color: str, background: str) -> str:
    return (
        f'<span class="proofly-chip" style="color:{color};background:{background}">'
        f"{escape(label)}</span>"
    )


def clean_snippet(text: str, limit: int = 220) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[#*_`]+", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rsplit(" ", 1)[0] + "…"
    return cleaned


def source_host(url: str) -> str:
    host = urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def http_image_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.strip()
    if url.startswith("https://") or url.startswith("http://"):
        return url
    return None


def youtube_thumb(url: str) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    video_id = None
    parts = [p for p in parsed.path.split("/") if p]
    if "youtu.be" in host and parts:
        video_id = parts[0]
    elif "youtube.com" in host:
        if parsed.path.startswith("/watch"):
            video_ids = parse_qs(parsed.query).get("v") or []
            video_id = video_ids[0] if video_ids else None
        elif parts and parts[0] in {"embed", "shorts", "live"} and len(parts) > 1:
            video_id = parts[1]
    if video_id:
        return f"https://img.youtube.com/vi/{video_id}/mqdefault.jpg"
    return None


def sentiment_badge(score: object) -> tuple[str, str, str] | None:
    if score is None:
        return None
    if isinstance(score, (int, float)):
        value = float(score)
    elif isinstance(score, str):
        try:
            value = float(score)
        except ValueError:
            return None
    else:
        return None
    if value >= 0.05:
        return f"Positive · {value:.2f}", "#1a7f37", "#dafbe1"
    if value <= -0.05:
        return f"Negative · {value:.2f}", "#cf222e", "#ffebe9"
    return f"Neutral · {value:.2f}", "#57606a", "#f6f8fa"


def render_trust_banner(data: dict, summary: dict, rows: list[dict]) -> None:
    names = [str(name) for name in data.get("degraded_sources") or [] if name]
    messages = []
    if not rows:
        messages.append("No review sources were found.")
    elif not summary.get("ai_generated"):
        messages.append("This is an extractive overview, not an AI-generated summary.")
    if names:
        logger.warning("Degraded review services: %s", ", ".join(names))
        labels = {
            "tavily_general": "Tavily general search",
            "tavily_video": "Tavily video search",
            "oriane_videos": "Oriane videos",
            "oriane_metadata": "Oriane metadata",
            "oriane_projection": "Oriane (basic video details only)",
            "nebius": "Nebius AI",
            "gmaps": "Google Maps",
        }
        services = ", ".join(labels.get(name, name.title()) for name in names)
        messages.append(f"Unavailable or partially available: {services}.")
    elif data.get("degraded"):
        messages.append("Some services were only partially available.")
    if not rows or names or data.get("degraded"):
        st.warning(" ".join(messages))
    elif messages:
        st.info(" ".join(messages))
    else:
        unit = "source" if len(rows) == 1 else "sources"
        st.success(f"AI summary based on {len(rows)} review {unit}.")


def render_hero_band(data: dict, summary: dict) -> None:
    label = escape(data.get("query_label") or "Review")
    category = escape(category_label(data.get("category"))) if data.get("category") else ""
    sentiment = (summary.get("overall_sentiment") or "mixed").lower()
    sent_color = SENTIMENT_COLORS.get(sentiment, "#57606a")
    ai_label = "AI synthesis" if summary.get("ai_generated") else "Source overview"
    if not (summary.get("text_source_count") or summary.get("video_source_count")):
        ai_label = "No review sources"
    category_chip = (
        f'<span class="proofly-chip" style="background:#eef2ff;color:#3730a3">{category}</span>'
        if category
        else ""
    )
    stats = stat_row(
        [
            ("Overall sentiment", sentiment.title(), sent_color),
            ("Text sources", str(summary.get("text_source_count", 0)), "#2563eb"),
            ("Video sources", str(summary.get("video_source_count", 0)), "#7c3aed"),
        ]
    )
    st.markdown(
        f'<div class="proofly-hero">'
        f'<div class="proofly-hero-title">{label}</div>'
        f'<div class="proofly-hero-meta">'
        f"{category_chip}"
        f'<span class="proofly-chip" style="background:{sent_color}22;color:{sent_color}">'
        f"Sentiment: {sentiment.title()}</span>"
        f'<span class="proofly-chip" style="background:#f1f5f9;color:#475569">'
        f"{escape(ai_label)}</span>"
        f"</div></div>{stats}",
        unsafe_allow_html=True,
    )


def _point_card(title: str, items: list[object], tone: str) -> str:
    if not items:
        return ""
    lis = "".join(f"<li>{escape(str(item))}</li>" for item in items)
    return (
        f'<div class="proofly-point"><div class="proofly-point-title" style="color:{tone}">'
        f"{escape(title)}</div><ul>{lis}</ul></div>"
    )


def render_summary_module(summary: dict) -> None:
    body = escape(summary.get("overall_review") or summary.get("headline") or "")
    pros, cons = summary.get("pros") or [], summary.get("cons") or []
    themes = summary.get("themes") or []
    points = _point_card("Highlights", pros, "#1a7f37") + _point_card("Concerns", cons, "#cf222e")
    point_class = "proofly-points single" if bool(pros) ^ bool(cons) else "proofly-points"
    points_html = f'<div class="{point_class}">{points}</div>' if points else ""
    themes_html = ""
    if themes:
        chips = "".join(
            f'<span class="proofly-theme">{escape(str(theme))}</span>' for theme in themes
        )
        themes_html = f'<div class="proofly-themes">{chips}</div>'
    if not (summary.get("text_source_count") or summary.get("video_source_count")):
        panel = "proofly-extractive-panel"
        title = "Search overview"
        note = "No review sources are available to verify this overview."
    elif summary.get("ai_generated"):
        panel = "proofly-ai-panel"
        title = "✦ What reviewers say"
        note = "AI-generated summary from extracted snippets."
    else:
        panel = "proofly-extractive-panel"
        title = "Overview from sources"
        note = "Extractive overview with local sentiment analysis and keyword extraction."
    st.markdown(
        f'<div class="{panel}">'
        f'<div class="proofly-panel-title">{title}</div>'
        f'<p class="proofly-body">{body}</p>'
        f"{points_html}{themes_html}"
        f'<p class="proofly-note">{note}</p></div>',
        unsafe_allow_html=True,
    )


def render_qa_card(data: dict) -> None:
    question = data.get("question")
    answer = data.get("question_answer")
    if not question or not answer:
        return
    st.markdown(
        f'<div class="proofly-qa">'
        f'<div class="proofly-kicker">Your question</div>'
        f'<p class="proofly-panel-title">{escape(str(question))}</p>'
        f'<p class="proofly-body">{escape(str(answer))}</p></div>',
        unsafe_allow_html=True,
    )


def render_results_aside(
    data: dict,
    summary: dict,
    place: dict,
    combined: list[dict],
) -> None:
    sentiment = (summary.get("overall_sentiment") or "mixed").lower()
    sent_color = SENTIMENT_COLORS.get(sentiment, "#57606a")
    tavily_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "tavily")
    oriane_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "oriane")
    reach_line = ""
    reach = data.get("social_reach") or {}
    reach_views = compact_count(reach.get("total_views"))
    if reach_views:
        reach_bits = [f"{reach_views} views"]
        reach_likes = compact_count(reach.get("total_likes"))
        if reach_likes:
            reach_bits.append(f"{reach_likes} likes")
        video_count = reach.get("video_count") or 0
        if video_count:
            reach_bits.append(f"{video_count} videos")
        platforms = reach.get("platforms") or []
        if platforms:
            reach_bits.append(", ".join(str(name).title() for name in platforms[:3]))
        reach_line = (
            f'<p class="proofly-aside-meta">Social reach · {escape(" · ".join(reach_bits))}</p>'
        )
    place_html = ""
    if place:
        name = place.get("name") or place.get("query") or ""
        name_html = f'<p class="proofly-place-name">{escape(str(name))}</p>' if name else ""
        rating_html = ""
        rating = place.get("rating")
        if rating is not None:
            count = place.get("ratings_count") or 0
            count_text = f"{count:,}" if isinstance(count, int) else escape(str(count))
            rating_html = (
                f'<p class="proofly-aside-meta">Google {escape(str(rating))} · '
                f"{count_text} ratings</p>"
            )
        maps = ""
        if place.get("maps_url"):
            maps = (
                f'<a class="proofly-link" style="margin-top:0.75rem" '
                f'href="{escape(str(place["maps_url"]), quote=True)}" '
                f'target="_blank" rel="noopener noreferrer">Open in Maps</a>'
            )
        static_html = ""
        static = place.get("static_map_url")
        if isinstance(static, str) and static:
            static_html = f'<img class="proofly-map" src="{escape(static, quote=True)}" alt="Map">'
        place_html = (
            "<hr class='proofly-rule'>"
            "<div class='proofly-aside-title'>Location</div>"
            f"{name_html}{rating_html}{maps}{static_html}"
        )
    st.markdown(
        '<div class="proofly-aside-wrap"><div class="proofly-aside">'
        '<div class="proofly-aside-title">At a glance</div>'
        f'<p class="proofly-panel-title" style="color:{sent_color}">Sentiment: '
        f"{sentiment.title()}</p>"
        f'<p class="proofly-aside-meta">{len(combined)} sources · {tavily_n} Tavily · '
        f"{oriane_n} Oriane</p>"
        f"{reach_line}"
        "<hr class='proofly-rule'>"
        '<div class="proofly-aside-title">Before you decide</div>'
        '<p class="proofly-aside-meta">Verify details before booking, buying, or attending.</p>'
        f"{place_html}</div></div>",
        unsafe_allow_html=True,
    )


def review_card(item: dict, tag: str, color: str) -> str:
    text = escape(item.get("text") or "")
    title = item.get("source_title") or ""
    url = item.get("url") or ""
    title_html = f'<p class="proofly-host">{escape(str(title))}</p>' if title else ""
    link = ""
    if url:
        link = (
            f'<a class="proofly-link" href="{escape(str(url), quote=True)}" '
            f'target="_blank" rel="noopener noreferrer">Source</a>'
        )
    body = f'<p class="proofly-detail">{text}</p>' if text else ""
    return (
        f'<article class="proofly-source-card">{chip(tag, "#ffffff", color)}'
        f'<div class="proofly-card-body">{body}{title_html}</div>{link}</article>'
    )


def compact_count(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    if number >= 1_000_000:
        text = f"{number / 1_000_000:.1f}M"
        return text.replace(".0M", "M")
    if number >= 1_000:
        text = f"{number / 1_000:.1f}K"
        return text.replace(".0K", "K")
    return f"{number:,}"


def format_duration(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        total = int(float(value))
    except (TypeError, ValueError):
        return None
    if total < 0:
        return None
    minutes, seconds = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def short_date(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    parsed = None
    for fmt in ("%a, %d %b %Y %H:%M:%S GMT",):
        try:
            parsed = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text[:16]
    return parsed.strftime("%b %-d, %Y")


def source_meta_line(row: dict) -> str:
    parts: list[str] = []
    platform = (row.get("platform") or "").strip()
    if platform:
        parts.append(platform.title())
    author = (row.get("author_name") or row.get("author_handle") or "").strip()
    if author:
        parts.append(author)
    if row.get("author_verified"):
        parts.append("Verified")
    published = short_date(row.get("published_at"))
    if published:
        parts.append(published)
    duration = format_duration(row.get("duration_sec"))
    if duration:
        parts.append(duration)
    views = compact_count(row.get("views_count"))
    if views:
        parts.append(f"{views} views")
    likes = compact_count(row.get("likes_count"))
    if likes:
        parts.append(f"{likes} likes")
    comments = compact_count(row.get("comments_count"))
    if comments:
        parts.append(f"{comments} comments")
    relevance = row.get("relevance_score")
    if isinstance(relevance, (int, float)) and not isinstance(relevance, bool):
        parts.append(f"Relevance {round(float(relevance) * 100)}%")
    return " · ".join(parts)


def render_combined_card(row: dict) -> str:
    provider = (row.get("provider") or "").lower()
    kind = (row.get("kind") or "").lower()
    title = row.get("title") or "Untitled source"
    url = row.get("url") or ""
    host = source_host(url)
    detail = clean_snippet(row.get("detail") or "")
    tags = row.get("tags") or []
    thumb = http_image_url(row.get("thumbnail_url")) or http_image_url(row.get("image_url"))
    if not thumb and kind == "video":
        thumb = youtube_thumb(url)
    favicon = http_image_url(row.get("favicon_url"))
    meta = source_meta_line(row)
    comment = ""
    comments = row.get("popular_comments") or []
    if comments:
        comment = str(comments[0]).strip()

    badges = []
    if provider in PROVIDER_STYLE:
        badges.append(chip(*PROVIDER_STYLE[provider]))
    elif provider:
        badges.append(chip(provider.title(), "#334155", "#f1f5f9"))
    if kind in KIND_STYLE:
        badges.append(chip(*KIND_STYLE[kind]))
    elif kind:
        badges.append(chip(kind.title(), "#334155", "#f1f5f9"))
    badge = sentiment_badge(row.get("sentiment_score"))
    if badge:
        badges.append(chip(*badge))
    thumb_html = ""
    if thumb:
        thumb_html = (
            f'<div class="proofly-thumb"><img src="{escape(thumb, quote=True)}" alt=""></div>'
        )
    host_html = ""
    if host or favicon:
        icon = ""
        if favicon:
            icon = f'<img class="proofly-favicon" src="{escape(favicon, quote=True)}" alt="">'
        host_html = f'<p class="proofly-host">{icon}{escape(host)}</p>'
    meta_html = f'<p class="proofly-meta">{escape(meta)}</p>' if meta else ""
    detail_html = f'<p class="proofly-detail">{escape(detail)}</p>' if detail else ""
    comment_html = f'<p class="proofly-comment">“{escape(comment)}”</p>' if comment else ""
    tags_html = ""
    if tags:
        tags_html = (
            '<div class="proofly-tags">'
            + "".join(chip(str(tag), "#475569", "#eef2ff") for tag in tags)
            + "</div>"
        )
    link_html = ""
    if url:
        link_html = (
            f'<a class="proofly-link" href="{escape(url, quote=True)}" '
            f'target="_blank" rel="noopener noreferrer">Open source</a>'
        )
    return (
        f'<article class="proofly-source-card">'
        f'<div class="proofly-badges">{"".join(badges)}</div>'
        f"{thumb_html}"
        f'<h4 class="proofly-card-title">{escape(str(title))}</h4>'
        f"{host_html}{meta_html}"
        f'<div class="proofly-card-body">{detail_html}{comment_html}{tags_html}</div>'
        f"{link_html}</article>"
    )


def preview_all_sources(
    rows: list[dict],
    *,
    limit: int = 6,
    oriane_count: int = 3,
) -> list[dict]:
    """Put several Oriane videos on the first All / All page with Tavily videos."""
    oriane_videos = [
        row
        for row in rows
        if (row.get("provider") or "").lower() == "oriane"
        and (row.get("kind") or "").lower() == "video"
    ]
    if not oriane_videos:
        return rows
    picked_oriane = oriane_videos[: min(oriane_count, limit)]
    picked = {id(row) for row in picked_oriane}
    tavily_videos = [
        row
        for row in rows
        if id(row) not in picked
        and (row.get("provider") or "").lower() == "tavily"
        and (row.get("kind") or "").lower() == "video"
    ]
    room = max(0, limit - len(picked_oriane))
    tavily_take = min(len(tavily_videos), 2 if room >= 2 else room)
    picked_tavily = tavily_videos[:tavily_take]
    picked.update(id(row) for row in picked_tavily)
    front: list[dict] = []
    oriane_left = list(picked_oriane)
    tavily_left = list(picked_tavily)
    while oriane_left or tavily_left:
        if tavily_left:
            front.append(tavily_left.pop(0))
        if oriane_left:
            front.append(oriane_left.pop(0))
    for row in rows:
        if len(front) >= limit:
            break
        if id(row) in picked:
            continue
        front.append(row)
        picked.add(id(row))
    return front + [row for row in rows if id(row) not in picked]


def render_combined_sources(combined: list[dict]) -> None:
    if not combined:
        return
    section_heading("Review sources")
    combined = [
        row for row in combined if (row.get("kind") or "").lower() in DISPLAY_KINDS
    ]
    if not combined:
        return
    tavily_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "tavily")
    oriane_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "oriane")
    text_n = sum(1 for row in combined if (row.get("kind") or "").lower() == "text")
    video_n = sum(1 for row in combined if (row.get("kind") or "").lower() == "video")
    st.caption(
        f"{len(combined)} hits · {tavily_n} Tavily · {oriane_n} Oriane · "
        f"{text_n} text · {video_n} video"
    )
    filter_cols = st.columns(2, gap="small")
    with filter_cols[0]:
        provider_choice = (
            st.segmented_control(
                "Provider",
                options=["All", "Tavily", "Oriane"],
                default="All",
                key="combined_provider_filter",
            )
            or "All"
        )
    with filter_cols[1]:
        kind_options = ["All"]
        if text_n:
            kind_options.append("Text")
        if video_n:
            kind_options.append("Video")
        kind_choice = (
            st.segmented_control(
                "Type",
                options=kind_options,
                default="All",
                key="combined_kind_filter",
            )
            or "All"
        )

    filtered = []
    for row in combined:
        provider = (row.get("provider") or "").lower()
        kind = (row.get("kind") or "").lower()
        if provider_choice != "All" and provider != provider_choice.lower():
            continue
        if kind_choice != "All" and kind != kind_choice.lower():
            continue
        filtered.append(row)

    if not filtered:
        st.info("No sources match this filter. Try All providers or a broader type.")
        return

    if provider_choice == "All" and kind_choice == "All":
        filtered = preview_all_sources(filtered)

    show_all = st.session_state.get("show_all_combined", False)
    visible_rows = filtered if show_all else filtered[:6]
    if visible_rows:
        cards = "".join(render_combined_card(row) for row in visible_rows)
        st.markdown(f'<div class="proofly-grid">{cards}</div>', unsafe_allow_html=True)
    remaining = len(filtered) - len(visible_rows)
    if remaining > 0:
        if st.button(f"More results ({remaining})"):
            st.session_state["show_all_combined"] = True
            st.rerun()
    elif show_all and len(filtered) > 6:
        if st.button("Show fewer results"):
            st.session_state["show_all_combined"] = False
            st.rerun()


def render_main_results(data: dict) -> None:
    combined = display_rows(data)
    summary = summary_for_display(data, combined)
    presentation = data.get("presentation") or {}
    place = data.get("place") or {}
    accent = accent_from_data(data)
    inject_design_tokens(accent)

    render_trust_banner(data, summary, combined)

    if data.get("vision_label"):
        st.success(f"Image recognized as: {data['vision_label']}")
    elif data.get("image_query_inferred"):
        st.warning("Image query was inferred — add a text hint for sharper results.")

    render_hero_band(data, summary)

    main_col, aside_col = st.columns([0.65, 0.35], gap="small")
    with main_col:
        render_summary_module(summary)
        render_qa_card(data)

        image_url = presentation.get("image_url")
        placeholder_image = isinstance(image_url, str) and "placehold.co/" in image_url
        if image_url and not (placeholder_image and invented_only_sources(data)):
            st.markdown(
                f'<figure class="proofly-figure">'
                f'<img src="{escape(str(image_url), quote=True)}" alt="">'
                f"<figcaption>Product / venue image</figcaption></figure>",
                unsafe_allow_html=True,
            )
        pricing = displayed_fact(presentation.get("pricing"), kind="pricing")
        conditions = displayed_fact(presentation.get("conditions"), kind="conditions")
        facts = []
        if pricing:
            facts.append(("Pricing", pricing))
        if conditions:
            facts.append(("Conditions", conditions))
        if facts:
            cells = "".join(
                f'<div class="proofly-fact"><div class="proofly-fact-label">{escape(label)}</div>'
                f'<p class="proofly-body">{escape(value)}</p></div>'
                for label, value in facts
            )
            columns = "1fr 1fr" if len(facts) == 2 else "1fr"
            st.markdown(
                f'<div class="proofly-facts" style="grid-template-columns:{columns}">{cells}</div>',
                unsafe_allow_html=True,
            )

        top_positive = [item for item in (summary.get("top_positive") or []) if real_review(item)]
        if top_positive:
            section_heading("Top positive reviews")
            cards = "".join(review_card(item, "Positive", "#1a7f37") for item in top_positive[:3])
            st.markdown(f'<div class="proofly-stack">{cards}</div>', unsafe_allow_html=True)
        top_negative = [item for item in (summary.get("top_negative") or []) if real_review(item)]
        if top_negative:
            section_heading("Top negative reviews")
            cards = "".join(review_card(item, "Negative", "#cf222e") for item in top_negative)
            st.markdown(f'<div class="proofly-stack">{cards}</div>', unsafe_allow_html=True)

        render_combined_sources(combined)

    with aside_col:
        render_results_aside(data, summary, place, combined)

    if place and not place.get("static_map_url") and place.get("embed_url"):
        embed = place.get("embed_url") or ""
        if "/maps/embed/v1/" in embed:
            with st.expander("Map embed"):
                components.iframe(embed, height=400)

    render_trace_feedback(data)


def relative_time(iso_value: str) -> str:
    try:
        then = datetime.fromisoformat(iso_value)
    except (TypeError, ValueError):
        return ""
    now = datetime.now(then.tzinfo) if then.tzinfo is not None else datetime.now()
    seconds = max(0, int((now - then).total_seconds()))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return then.strftime("%b %-d")


def sample_image_bytes(title: str, subtitle: str) -> bytes:
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (720, 420), "#111827")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((28, 28, 692, 392), radius=28, outline="#f8fafc", width=4)
    draw.rounded_rectangle((56, 56, 220, 96), radius=12, fill="#7c3aed")
    title_font = ImageFont.load_default()
    subtitle_font = title_font
    badge_font = title_font
    try:
        title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 64)
        subtitle_font = ImageFont.truetype("DejaVuSans.ttf", 32)
        badge_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 20)
    except OSError:
        pass
    draw.text((72, 64), "FILM", fill="#ffffff", font=badge_font)
    draw.text((56, 170), title, fill="#f8fafc", font=title_font)
    draw.text((56, 250), subtitle, fill="#cbd5e1", font=subtitle_font)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def langfuse_session_id() -> str:
    key = "langfuse_session_id"
    if key not in st.session_state:
        st.session_state[key] = str(uuid.uuid4())
    return st.session_state[key]


def langfuse_user_id() -> str:
    key = "langfuse_user_id"
    if key not in st.session_state:
        st.session_state[key] = str(uuid.uuid4())
    return st.session_state[key]


def attach_observability_fields(payload: dict) -> dict:
    payload = dict(payload)
    payload["session_id"] = langfuse_session_id()
    payload["user_id"] = langfuse_user_id()
    return payload


def render_trace_feedback(data: dict) -> None:
    trace_id = data.get("langfuse_trace_id")
    trace_url = data.get("langfuse_trace_url")
    if isinstance(trace_url, str) and trace_url:
        st.link_button("View trace", trace_url)
    elif isinstance(trace_id, str) and trace_id:
        st.caption(f"Trace {trace_id}")
    if not isinstance(trace_id, str) or not trace_id:
        return
    choice_key = f"feedback-{trace_id}"
    choice = st.session_state.get(choice_key)
    if choice == "useful":
        st.caption("Marked useful")
        return
    if choice == "not_useful":
        st.caption("Marked not useful")
        return
    useful_col, unused_col = st.columns(2)
    useful = useful_col.button("Useful", key=f"{choice_key}-useful")
    not_useful = unused_col.button("Not useful", key=f"{choice_key}-not")
    if useful or not_useful:
        if send_feedback(API_URL, trace_id, useful):
            st.session_state[choice_key] = "useful" if useful else "not_useful"
            st.rerun()
        else:
            st.warning("Feedback was not confirmed. Please try again.")


def suggestion_payload(suggestion: dict) -> dict:
    payload = {
        "input_mode": suggestion["input_mode"],
    }
    if suggestion["input_mode"] == "text":
        payload["text"] = suggestion.get("text") or ""
    elif suggestion["input_mode"] == "url":
        payload["url"] = suggestion.get("url") or ""
    else:
        image_bytes = sample_image_bytes(
            suggestion.get("image_title") or suggestion["title"],
            suggestion.get("image_subtitle") or suggestion["category"],
        )
        payload["image_base64"] = base64.b64encode(image_bytes).decode()
        if suggestion.get("text_hint"):
            payload["text_hint"] = suggestion["text_hint"]
    if (suggestion.get("question") or "").strip():
        payload["question"] = suggestion["question"].strip()
    return payload


def run_review_search(payload: dict, history: SearchHistory) -> bool:
    st.session_state["show_all_combined"] = False
    payload = attach_observability_fields(payload)
    status_factory = getattr(st, "status", None)
    status_ctx = (
        status_factory("Building review intelligence…", expanded=True)
        if callable(status_factory)
        else nullcontext()
    )

    with status_ctx:
        try:
            if callable(status_factory):
                st.write("Resolving your query…")
                st.write("Searching text and video sources…")
            resp = httpx.post(
                f"{API_URL}/api/v1/flows/review-summary",
                params={"compact": "true"},
                json=payload,
                timeout=60.0,
            )
            if callable(status_factory):
                st.write("Synthesizing summary…")
            resp.raise_for_status()
            result = resp.json()
            st.session_state["review"] = result
            history.remember(payload, result)
            if callable(status_factory) and hasattr(status_ctx, "update"):
                status_ctx.update(label="Review ready", state="complete", expanded=False)
            return True
        except httpx.HTTPError as exc:
            st.session_state["search_error"] = f"Backend error: {exc}"
            if callable(status_factory) and hasattr(status_ctx, "update"):
                status_ctx.update(label="Search failed", state="error")
            return False


def apply_suggestion(suggestion: dict) -> None:
    st.session_state["pending_form"] = {
        "category": suggestion.get("category"),
        "input_mode": suggestion.get("input_mode"),
        "text": suggestion.get("text") or "",
        "url": suggestion.get("url") or "",
        "text_hint": suggestion.get("text_hint") or "",
        "question": suggestion.get("question") or "",
    }
    st.session_state["pending_run_payload"] = suggestion_payload(suggestion)
    st.rerun()


def render_empty_results() -> None:
    st.markdown(
        '<p class="proofly-empty-copy">Get a trust-oriented rollup of reviews '
        "before you book, buy, or attend — from a name, photo, or link.</p>"
        '<p class="proofly-empty-copy proofly-empty-copy-secondary">'
        "Choose <strong>text</strong>, <strong>image</strong>, or <strong>url</strong>, "
        "optionally ask a question, then <strong>Prove it</strong>.</p>"
        '<p class="proofly-empty-kicker">Start with an example</p>',
        unsafe_allow_html=True,
    )
    cols = st.columns(3, gap="small")
    for col, suggestion in zip(cols, SUGGESTIONS, strict=True):
        with col:
            st.markdown('<div class="proofly-suggest"></div>', unsafe_allow_html=True)
            with st.container(border=True):
                kind = category_label(suggestion["category"]).title()
                st.caption(f"{kind} · {input_mode_label(suggestion['input_mode'])}")
                st.markdown(f"**{suggestion['title']}**")
                st.write(suggestion["blurb"])
                if suggestion.get("question"):
                    st.caption(f"“{suggestion['question']}”")
                if st.button(
                    "Run example",
                    key=f"suggestion-{suggestion['id']}",
                    width="stretch",
                ):
                    apply_suggestion(suggestion)


def apply_pending_form() -> None:
    pending = st.session_state.pop("pending_form", None)
    if not pending:
        return
    if pending.get("input_mode") in {"text", "image", "url"}:
        st.session_state["search_input_mode"] = pending["input_mode"]
    st.session_state["search_text"] = pending.get("text") or ""
    st.session_state["search_url"] = pending.get("url") or ""
    st.session_state["search_hint"] = pending.get("text_hint") or ""
    st.session_state["search_question"] = pending.get("question") or ""


def restore_history_item(history: SearchHistory, item: dict) -> None:
    result = history.restore(item)
    if result is None:
        st.error("Could not load this search. Please try again.")
        return
    st.session_state.pop("search_error", None)
    st.session_state["review"] = result
    st.session_state["show_all_combined"] = False
    st.session_state["pending_form"] = {
        "category": item.get("category"),
        "input_mode": item.get("input_mode"),
        "text": item.get("text") or "",
        "url": item.get("url") or "",
        "text_hint": item.get("text_hint") or "",
        "question": item.get("question") or "",
    }
    st.rerun()


def render_recent_searches(history: SearchHistory) -> None:
    st.markdown("### Recent searches")
    if not history.remote_available:
        st.caption("Remote history unavailable. Showing local and cached searches.")
    if history.local_error:
        st.warning(history.local_error)
    items = history.items
    if not items:
        st.caption("Searches you run will show up here.")
        return
    for item in items:
        label = (item.get("label") or "Search").strip() or "Search"
        if len(label) > 34:
            label = label[:33].rstrip() + "…"
        clicked = st.button(
            label,
            key=f"history-{item['id']}",
            type="primary" if item["id"] == history.active_id else "secondary",
            width="stretch",
        )
        meta = " · ".join(
            part
            for part in (
                category_label(item.get("category")) if item.get("category") else "",
                input_mode_label(item.get("input_mode")) if item.get("input_mode") else "",
                relative_time(item.get("searched_at") or ""),
                "Local only" if (item.get("result") or {}).get("history_saved") is False else "",
            )
            if part
        )
        if item.get("question"):
            meta = f"{meta} · {item['question']}" if meta else item["question"]
        if meta:
            st.caption(meta)
        if clicked:
            restore_history_item(history, item)
    if st.button("Clear history", key="clear_search_history", width="stretch"):
        if history.clear():
            st.rerun()
        else:
            st.error(history.clear_error or history.local_error)


st.set_page_config(
    page_title="Proofly Reviews",
    page_icon="✓",
    layout="wide",
    initial_sidebar_state="expanded",
)
if "history" not in st.session_state:
    st.session_state["history"] = SearchHistory(API_URL, HISTORY_PATH)
history = st.session_state["history"]
history.refresh()
apply_pending_form()
if "search_input_mode" not in st.session_state:
    st.session_state["search_input_mode"] = "text"
if "search_text" not in st.session_state:
    st.session_state["search_text"] = "Harbor Quay Inn"
if "search_url" not in st.session_state:
    st.session_state["search_url"] = ""
if "search_hint" not in st.session_state:
    st.session_state["search_hint"] = ""
if "search_question" not in st.session_state:
    st.session_state["search_question"] = ""

with st.sidebar:
    st.header("Search")
    input_mode = st.radio(
        "Search by",
        ["text", "image", "url"],
        horizontal=True,
        key="search_input_mode",
        format_func=input_mode_label,
    )
    text_val = ""
    text_hint = ""
    url_val = ""
    image_b64 = None
    if input_mode == "text":
        text_val = st.text_input("Name or query", key="search_text")
    elif input_mode == "url":
        url_val = st.text_input(
            "Link",
            placeholder="https://site.com/product-or-event-page",
            key="search_url",
        )
    else:
        upload = st.file_uploader("Photo", type=["png", "jpg", "jpeg", "webp"])
        text_hint = st.text_input(
            "Words in the photo (optional)",
            placeholder="Name, title, or logo text",
            key="search_hint",
        )
        if upload is not None:
            image_b64 = base64.b64encode(upload.getvalue()).decode()
            st.image(upload, caption="Input", width="stretch")

    question = st.text_input(
        "Question (optional)",
        placeholder="e.g. Is it good for kids? Worth the fee?",
        key="search_question",
    )

    if st.button("Prove it", type="primary", width="stretch"):
        st.session_state.pop("search_error", None)
        payload = {"input_mode": input_mode}
        if input_mode == "text":
            payload["text"] = text_val
        elif input_mode == "url":
            payload["url"] = url_val
        else:
            payload["image_base64"] = image_b64 or ""
            if text_hint.strip():
                payload["text_hint"] = text_hint.strip()
        if question.strip():
            payload["question"] = question.strip()
        run_review_search(payload, history)

    pending_payload = st.session_state.pop("pending_run_payload", None)
    if pending_payload:
        st.session_state.pop("search_error", None)
        run_review_search(pending_payload, history)

    if st.session_state.get("search_error"):
        st.error(st.session_state["search_error"])

    st.divider()
    render_recent_searches(history)

inject_design_tokens(DEFAULT_ACCENT)
st.title("Proofly")
st.markdown(
    '<p class="proofly-app-subtitle">Reviews from the web and video, in one summary</p>',
    unsafe_allow_html=True,
)

data = st.session_state.get("review")
if not data:
    render_empty_results()
    st.stop()

render_main_results(data)
