import re
from urllib.parse import urlparse

from app.api.schemas import Category, InputMode, ResolvedQuery, ReviewFlowRequest

_GENERIC = {
    Category.product: "popular product customer reviews",
    Category.event: "event attendee reviews feedback",
    Category.bank: "bank customer service reviews",
    Category.hotel: "hotel guest reviews",
    Category.restaurant: "restaurant diner reviews",
    Category.app: "app store user reviews",
    Category.movie: "movie audience reviews",
    Category.book: "book reader reviews",
    Category.course: "online course student reviews",
    Category.destination: "travel destination visitor reviews",
}

_SUFFIX = {
    Category.product: "product reviews",
    Category.event: "event reviews",
    Category.bank: "bank reviews",
    Category.hotel: "hotel reviews",
    Category.restaurant: "restaurant reviews",
    Category.app: "app reviews",
    Category.movie: "movie reviews",
    Category.book: "book reviews",
    Category.course: "course reviews",
    Category.destination: "travel reviews",
}

_NOISE_TOKENS = {
    "www",
    "com",
    "net",
    "org",
    "io",
    "html",
    "htm",
    "php",
    "aspx",
    "index",
    "review",
    "reviews",
    "product",
    "item",
    "dp",
    "p",
    "en",
    "us",
}


def label_from_url(raw_url: str) -> str:
    """Derive a human-ish entity label from a link (slug preferred, host fallback)."""
    parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
    host = (parsed.netloc or "").lower().removeprefix("www.")
    segments = [s for s in re.split(r"[/?#]", parsed.path) if s]
    best = ""
    for seg in segments:
        seg = re.sub(r"\.(html?|php|aspx?)$", "", seg, flags=re.I)
        words = [
            w
            for w in re.split(r"[-_+~%.]+", seg)
            if w and not w.isdigit() and w.lower() not in _NOISE_TOKENS
        ]
        candidate = " ".join(words)
        if len(candidate) > len(best):
            best = candidate
    if best:
        return best[:120]
    return host or raw_url[:120]


def resolve_query(
    req: ReviewFlowRequest, *, vision_label: str | None = None
) -> ResolvedQuery:
    if req.input_mode == InputMode.text:
        if not req.text or not req.text.strip():
            raise ValueError("text_required")
        base = req.text.strip()
        image_query_inferred = False
    elif req.input_mode == InputMode.url:
        raw_url = req.url or ""
        base = label_from_url(raw_url)
        parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
        host = str(parsed.netloc or "").lower().removeprefix("www.")
        domain = host.split(".")[0] if host else ""
        if domain and domain not in base.lower():
            base = f"{base} {domain}"
        image_query_inferred = False
    else:
        if vision_label:
            base = vision_label
        elif req.text_hint and req.text_hint.strip():
            base = req.text_hint.strip()
        else:
            base = _GENERIC[req.category]
        image_query_inferred = not bool(vision_label or (req.text_hint or "").strip())

    suffix = _SUFFIX[req.category]
    question = (req.question or "").strip()

    general = f"{base} {suffix}"
    if question:
        general = f"{general} {question}"
    video = f"{base} {suffix} video youtube"
    return ResolvedQuery(
        label=base,
        general_query=general,
        video_query=video,
        image_query_inferred=image_query_inferred,
        vision_label=vision_label,
    )
