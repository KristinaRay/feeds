"""Jury demo — text, image, or link → review search → review intelligence."""

import base64
import json
import logging
import os
import re
import uuid
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import streamlit as st
import streamlit.components.v1 as components

logger = logging.getLogger(__name__)

API_URL = os.getenv("PROOFLY_API_URL", "http://127.0.0.1:8000").rstrip("/")
HISTORY_PATH = Path(__file__).resolve().parent / ".search_history.json"
HISTORY_LIMIT = 15

CATEGORIES = [
    "product",
    "event",
    "bank",
    "hotel",
    "restaurant",
    "app",
    "movie",
    "book",
    "course",
    "destination",
]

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
        "blurb": "Text search for a family-friendly hotel stay.",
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
        "blurb": "Paste a restaurant page and ask about the wait.",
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
        "blurb": "Try an image search with a movie title hint.",
        "image_title": "DUNE",
        "image_subtitle": "PART TWO",
    },
]


def _history_fingerprint(entry: dict) -> tuple:
    return (
        (entry.get("label") or "").strip().lower(),
        entry.get("category"),
        entry.get("input_mode"),
        (entry.get("question") or "").strip().lower(),
        (entry.get("text") or "").strip().lower(),
        (entry.get("url") or "").strip().lower(),
        (entry.get("text_hint") or "").strip().lower(),
    )


def load_search_history() -> list[dict]:
    if "search_history" in st.session_state:
        return st.session_state["search_history"]
    items: list[dict] = []
    if HISTORY_PATH.exists():
        try:
            loaded = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                items = [item for item in loaded if isinstance(item, dict) and item.get("id")]
        except (OSError, json.JSONDecodeError):
            logger.warning("Could not read saved search history")
    st.session_state["search_history"] = items
    return items


def save_search_history(items: list[dict]) -> None:
    st.session_state["search_history"] = items
    try:
        HISTORY_PATH.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("Could not persist search history")


def search_label(payload: dict, result: dict) -> str:
    label = (result.get("query_label") or "").strip()
    if label:
        return label
    for key in ("text", "text_hint", "url"):
        value = (payload.get(key) or "").strip()
        if value:
            return value
    return "Image search"


def remember_search(payload: dict, result: dict) -> None:
    entry = {
        "id": uuid.uuid4().hex,
        "label": search_label(payload, result),
        "category": payload.get("category"),
        "input_mode": payload.get("input_mode"),
        "question": payload.get("question") or "",
        "text": payload.get("text") or "",
        "url": payload.get("url") or "",
        "text_hint": payload.get("text_hint") or "",
        "searched_at": datetime.now().isoformat(timespec="seconds"),
        "result": result,
    }
    fingerprint = _history_fingerprint(entry)
    history = [
        item for item in load_search_history() if _history_fingerprint(item) != fingerprint
    ]
    history.insert(0, entry)
    save_search_history(history[:HISTORY_LIMIT])
    st.session_state["active_history_id"] = entry["id"]


def relative_time(iso_value: str) -> str:
    try:
        then = datetime.fromisoformat(iso_value)
    except (TypeError, ValueError):
        return ""
    seconds = max(0, int((datetime.now() - then).total_seconds()))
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


def suggestion_payload(suggestion: dict) -> dict:
    payload = {
        "category": suggestion["category"],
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


def run_review_search(payload: dict) -> bool:
    st.session_state["show_all_combined"] = False
    with st.spinner("Searching text & video sources…"):
        try:
            resp = httpx.post(
                f"{API_URL}/api/v1/flows/review-summary",
                json=payload,
                timeout=60.0,
            )
            resp.raise_for_status()
            result = resp.json()
            st.session_state["review"] = result
            remember_search(payload, result)
            return True
        except httpx.HTTPError as exc:
            st.session_state["search_error"] = f"Backend error: {exc}"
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
        """
        <style>
        .proofly-empty-copy {
            text-align: center;
            margin: 1.5rem auto 0.4rem;
            max-width: 42rem;
            color: #334155;
            font-size: 1.05rem;
            line-height: 1.55;
        }
        .proofly-empty-kicker {
            text-align: center;
            color: #64748b;
            font-size: 0.92rem;
            margin: 1.4rem 0 0.8rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    left, center, right = st.columns([0.6, 3.2, 0.6])
    with center:
        st.markdown(
            '<p class="proofly-empty-copy">Choose <strong>text</strong>, '
            "<strong>image</strong>, or <strong>url</strong>, pick a category, "
            "optionally ask a question, then <strong>Prove it</strong>.</p>",
            unsafe_allow_html=True,
        )
        st.markdown(
            '<p class="proofly-empty-kicker">Or try one of these searches</p>',
            unsafe_allow_html=True,
        )
        cols = st.columns(3)
        for col, suggestion in zip(cols, SUGGESTIONS, strict=True):
            with col:
                with st.container(border=True):
                    st.caption(
                        f"{suggestion['category']} · {suggestion['input_mode']}"
                    )
                    st.markdown(f"**{suggestion['title']}**")
                    st.write(suggestion["blurb"])
                    if suggestion.get("question"):
                        st.caption(f"“{suggestion['question']}”")
                    if st.button(
                        "Try this",
                        key=f"suggestion-{suggestion['id']}",
                        width="stretch",
                    ):
                        apply_suggestion(suggestion)


def apply_pending_form() -> None:
    pending = st.session_state.pop("pending_form", None)
    if not pending:
        return
    if pending.get("category") in CATEGORIES:
        st.session_state["search_category"] = pending["category"]
    if pending.get("input_mode") in {"text", "image", "url"}:
        st.session_state["search_input_mode"] = pending["input_mode"]
    st.session_state["search_text"] = pending.get("text") or ""
    st.session_state["search_url"] = pending.get("url") or ""
    st.session_state["search_hint"] = pending.get("text_hint") or ""
    st.session_state["search_question"] = pending.get("question") or ""


def restore_history_item(item: dict) -> None:
    result = item.get("result")
    if not isinstance(result, dict):
        return
    st.session_state["review"] = result
    st.session_state["show_all_combined"] = False
    st.session_state["active_history_id"] = item.get("id")
    st.session_state["pending_form"] = {
        "category": item.get("category"),
        "input_mode": item.get("input_mode"),
        "text": item.get("text") or "",
        "url": item.get("url") or "",
        "text_hint": item.get("text_hint") or "",
        "question": item.get("question") or "",
    }
    st.rerun()


def render_recent_searches() -> None:
    st.markdown("### Recent searches")
    history = load_search_history()
    if not history:
        st.caption("Searches you run will show up here.")
        return
    active_id = st.session_state.get("active_history_id")
    for item in history:
        label = (item.get("label") or "Search").strip() or "Search"
        if len(label) > 34:
            label = label[:33].rstrip() + "…"
        clicked = st.button(
            label,
            key=f"history-{item['id']}",
            type="primary" if item.get("id") == active_id else "secondary",
            width="stretch",
        )
        meta = " · ".join(
            part
            for part in (
                item.get("category"),
                item.get("input_mode"),
                relative_time(item.get("searched_at") or ""),
            )
            if part
        )
        if item.get("question"):
            meta = f"{meta} · {item['question']}" if meta else item["question"]
        if meta:
            st.caption(meta)
        if clicked:
            restore_history_item(item)
    if st.button("Clear history", key="clear_search_history", width="stretch"):
        save_search_history([])
        st.session_state.pop("active_history_id", None)
        st.rerun()


st.set_page_config(
    page_title="Proofly Reviews",
    page_icon="✓",
    layout="wide",
    initial_sidebar_state="expanded",
)
load_search_history()
apply_pending_form()
if "search_category" not in st.session_state:
    st.session_state["search_category"] = "hotel"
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
    category = st.selectbox("Category", CATEGORIES, key="search_category")
    input_mode = st.radio(
        "Input", ["text", "image", "url"], horizontal=True, key="search_input_mode"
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
        upload = st.file_uploader("Image", type=["png", "jpg", "jpeg", "webp"])
        text_hint = st.text_input(
            "Hint (optional)",
            placeholder="Name on card / logo text",
            key="search_hint",
        )
        if upload is not None:
            image_b64 = base64.b64encode(upload.getvalue()).decode()
            st.image(upload, caption="Input", use_container_width=True)

    question = st.text_input(
        "Your question (optional)",
        placeholder="e.g. Is it good for kids? Worth the fee?",
        key="search_question",
    )

    if st.button("Prove it", type="primary"):
        st.session_state.pop("search_error", None)
        payload = {"category": category, "input_mode": input_mode}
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
        run_review_search(payload)

    pending_payload = st.session_state.pop("pending_run_payload", None)
    if pending_payload:
        st.session_state.pop("search_error", None)
        run_review_search(pending_payload)

    if st.session_state.get("search_error"):
        st.error(st.session_state["search_error"])

    st.divider()
    render_recent_searches()

st.title("Proofly")
st.caption("Text, image, or link in → text & video review signals → review intelligence")

data = st.session_state.get("review")
if not data:
    render_empty_results()
    st.stop()

summary = data["summary"]
presentation = data.get("presentation") or {}
if data.get("degraded"):
    sources = ", ".join(data.get("degraded_sources", []))
    logger.warning("Degraded — fixtures or partial upstream: %s", sources)
if data.get("vision_label"):
    st.success(f"Image recognized as: {data['vision_label']}")
elif data.get("image_query_inferred"):
    st.warning("Image query was inferred — add a text hint for sharper results.")

SENTIMENT_COLORS = {
    "positive": "#1a7f37",
    "negative": "#cf222e",
    "mixed": "#9a6700",
    "neutral": "#57606a",
}
CHIP_COLORS = ["#7c3aed", "#2563eb", "#059669", "#d97706", "#dc2626", "#db2777"]


def stat_card(title, value, accent="#57606a"):
    st.markdown(
        f'<div style="border:1px solid #e6e8eb;border-top:4px solid {accent};'
        f'border-radius:10px;padding:14px 16px">'
        f'<div style="font-size:26px;font-weight:700;color:{accent}">{value}</div>'
        f'<div style="font-size:13px;color:#57606a">{title}</div></div>',
        unsafe_allow_html=True,
    )


sentiment = (summary.get("overall_sentiment") or "—").lower()
m1, m2, m3, m4 = st.columns(4)
with m1:
    stat_card(
        "Overall sentiment",
        sentiment.title(),
        SENTIMENT_COLORS.get(sentiment, "#57606a"),
    )
with m2:
    stat_card("Text sources", summary.get("text_source_count", 0), "#2563eb")
with m3:
    stat_card("Video sources", summary.get("video_source_count", 0), "#7c3aed")
with m4:
    stat_card("Latency", f"{data.get('latency_ms', '—')} ms", "#059669")

with st.container(border=True):
    st.markdown("### Overall summary")
    if summary.get("ai_generated"):
        st.caption("Synthesized by Nebius from all extracted text & video review snippets.")
    else:
        st.caption(
            "Extractive summary (Tavily overview + keyword signals). "
            "Set `NEBIUS_API_KEY` and `NEBIUS_RESEARCH_MODEL` for a full AI rollup."
        )
    st.write(summary.get("overall_review") or summary.get("headline", ""))
    pros, cons = summary.get("pros") or [], summary.get("cons") or []
    if pros:
        st.markdown("**Highlights**")
        for p in pros:
            st.write(f"- {p}")
    if cons:
        st.markdown("**Concerns**")
        for c in cons:
            st.write(f"- {c}")
    themes = summary.get("themes") or []
    if themes:
        chips = "".join(
            f'<span style="display:inline-block;margin:4px;padding:6px 14px;'
            f'border-radius:16px;font-size:13px;font-weight:600;color:#fff;'
            f'background:{CHIP_COLORS[i % len(CHIP_COLORS)]}">{t}</span>'
            for i, t in enumerate(themes)
        )
        st.markdown(f"<div>{chips}</div>", unsafe_allow_html=True)

if data.get("question") and data.get("question_answer"):
    st.subheader("Your question")
    st.markdown(f"**Q:** {data['question']}")
    st.info(data["question_answer"])

if presentation.get("image_url"):
    st.image(
        presentation["image_url"],
        caption="Product / venue image",
        use_container_width=True,
    )
st.markdown("**Pricing**")
st.info(presentation.get("pricing") or "—")
st.markdown("**Conditions**")
st.info(presentation.get("conditions") or "—")

place = data.get("place") or {}
if place:
    with st.container(border=True):
        st.subheader("Google Maps")
        if place.get("name"):
            st.markdown(f"**{place['name']}**")
        elif place.get("query"):
            st.markdown(f"**{place['query']}**")
        if place.get("address"):
            st.write(place["address"])
        rating = place.get("rating")
        if rating is not None:
            count = place.get("ratings_count") or 0
            st.write(f"Google rating: **{rating}** ({count:,} reviews)")
        if place.get("maps_url"):
            st.link_button("Open in Google Maps", place["maps_url"])
        static = place.get("static_map_url")
        embed = place.get("embed_url")
        if static:
            st.image(static, caption="Map preview", use_container_width=True)
        elif embed and "/maps/embed/v1/" in embed:
            components.iframe(embed, height=400)
        elif not static and not embed:
            st.caption(
                "Add `GOOGLE_MAPS_API_KEY` for a clean map preview. "
                "We omit the key-free Google iframe because it shows grey "
                "guest-review and translation disclaimers."
            )

def review_card(item, tag, color):
    with st.container(border=True):
        st.markdown(
            f'<span style="font-size:11px;font-weight:600;color:#fff;'
            f'background:{color};border-radius:10px;padding:2px 8px">{tag}</span>',
            unsafe_allow_html=True,
        )
        if item.get("text"):
            st.markdown(item["text"])
        if item.get("source_title"):
            st.caption(item["source_title"])
        if item.get("url"):
            st.link_button("Source", item["url"], key=f"{tag}-{item['url']}")


st.subheader("Top positive reviews")
for item in summary.get("top_positive", [])[:3]:
    review_card(item, "Positive", "#1a7f37")

top_negative = (summary.get("top_negative") or [])[:3]
if top_negative:
    st.subheader("Top negative reviews")
    for item in top_negative:
        review_card(item, "Negative", "#cf222e")

PROVIDER_STYLE = {
    "tavily": ("Tavily", "#1d4ed8", "#dbeafe"),
    "oriane": ("Oriane", "#6d28d9", "#ede9fe"),
}
KIND_STYLE = {
    "text": ("Text review", "#334155", "#f1f5f9"),
    "video": ("Video", "#0f766e", "#ccfbf1"),
    "metadata": ("Metadata", "#9a6700", "#fff8c5"),
}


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


def sentiment_badge(score) -> tuple[str, str, str] | None:
    if score is None:
        return None
    try:
        value = float(score)
    except (TypeError, ValueError):
        return None
    if value >= 2:
        return f"Positive · {value:.1f}", "#1a7f37", "#dafbe1"
    if value > 0:
        return f"Leaning positive · {value:.1f}", "#1a7f37", "#dafbe1"
    if value < 0:
        return f"Negative · {value:.1f}", "#cf222e", "#ffebe9"
    return f"Neutral · {value:.1f}", "#57606a", "#f6f8fa"


def chip(label: str, color: str, background: str) -> str:
    return (
        f'<span style="display:inline-block;margin:0 6px 6px 0;padding:3px 9px;'
        f'border-radius:999px;font-size:11px;font-weight:600;color:{color};'
        f'background:{background}">{escape(label)}</span>'
    )


def render_combined_card(row: dict, idx: int) -> None:
    provider = (row.get("provider") or "").lower()
    kind = (row.get("kind") or "").lower()
    title = row.get("title") or "Untitled source"
    url = row.get("url") or ""
    host = source_host(url)
    detail = clean_snippet(row.get("detail") or "")
    tags = row.get("tags") or []
    thumb = http_image_url(row.get("thumbnail_url"))
    if not thumb and kind == "video":
        thumb = youtube_thumb(url)

    with st.container(border=True, height="stretch"):
        badges = []
        if provider in PROVIDER_STYLE:
            badges.append(chip(*PROVIDER_STYLE[provider]))
        elif provider:
            badges.append(chip(provider.title(), "#334155", "#f1f5f9"))
        if kind in KIND_STYLE:
            badges.append(chip(*KIND_STYLE[kind]))
        elif kind:
            badges.append(chip(kind.title(), "#334155", "#f1f5f9"))
        sentiment = sentiment_badge(row.get("sentiment_score"))
        if sentiment:
            badges.append(chip(*sentiment))
        st.markdown("".join(badges), unsafe_allow_html=True)

        if thumb:
            safe_thumb = escape(thumb, quote=True)
            st.markdown(
                f'<div style="width:100%;aspect-ratio:16/9;overflow:hidden;'
                f'border-radius:10px;background:#f1f5f9;margin:2px 0 8px">'
                f'<img src="{safe_thumb}" alt="" '
                f'style="width:100%;height:100%;object-fit:cover;display:block">'
                f"</div>",
                unsafe_allow_html=True,
            )

        st.markdown(
            f'<div style="font-size:16px;font-weight:650;line-height:1.35;'
            f'margin:2px 0 4px">{escape(title)}</div>',
            unsafe_allow_html=True,
        )
        if host:
            st.caption(host)
        if detail:
            st.write(detail)
        if tags:
            tag_html = "".join(chip(str(tag), "#475569", "#eef2ff") for tag in tags)
            st.markdown(tag_html, unsafe_allow_html=True)
        if url:
            st.link_button("Open source", url, key=f"combined-open-{idx}-{url}")


combined = data.get("combined_results") or []
if combined:
    st.subheader("Review sources")
    tavily_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "tavily")
    oriane_n = sum(1 for row in combined if (row.get("provider") or "").lower() == "oriane")
    text_n = sum(1 for row in combined if (row.get("kind") or "").lower() == "text")
    video_n = sum(1 for row in combined if (row.get("kind") or "").lower() == "video")
    meta_n = sum(1 for row in combined if (row.get("kind") or "").lower() == "metadata")
    st.caption(
        f"{len(combined)} combined hits · {tavily_n} Tavily · {oriane_n} Oriane · "
        f"{text_n} text · {video_n} video"
        + (f" · {meta_n} metadata" if meta_n else "")
    )

    filter_cols = st.columns([1.2, 1.6])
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
        if meta_n:
            kind_options.append("Metadata")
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
        st.info("No results match this filter.")
    else:
        show_all = st.session_state.get("show_all_combined", False)
        visible_rows = filtered if show_all else filtered[:6]
        for start in range(0, len(visible_rows), 2):
            cols = st.columns(2, gap="medium")
            for offset, row in enumerate(visible_rows[start : start + 2]):
                with cols[offset]:
                    render_combined_card(row, start + offset)
        remaining = len(filtered) - len(visible_rows)
        if remaining > 0:
            if st.button(f"More results ({remaining})"):
                st.session_state["show_all_combined"] = True
                st.rerun()
        elif show_all and len(filtered) > 6:
            if st.button("Show fewer results"):
                st.session_state["show_all_combined"] = False
                st.rerun()
