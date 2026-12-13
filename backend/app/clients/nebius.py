import json
import logging
import re
from typing import Any

import httpx

from app.api.schemas import Category
from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import (
    observation,
    redact_messages,
    usage_from_completion,
)

logger = logging.getLogger(__name__)

_CATEGORY_PROMPT = (
    "Classify this review search.\n"
    "Categories:\n"
    "- product: a physical or consumer product\n"
    "- event: a concert, conference, show, or other event\n"
    "- bank: a bank, card, or banking service\n"
    "- hotel: a hotel, inn, or lodging stay\n"
    "- restaurant: a restaurant, cafe, or dining place\n"
    "- app: a software application or mobile app\n"
    "- movie: a film or movie\n"
    "- book: a book or novel\n"
    "- course: an online course or class\n"
    "- destination: a city, country, or travel destination\n"
    "- news: a news story, claim, or fact check\n"
    "Use the name, link, hint, image label, and question together.\n"
    "Choose the category of the thing being searched, not related source material.\n"
    "A film title is a movie even when the film adapts a book.\n"
    "A question about a film, sequel, cast, or director selects movie.\n"
    "If the question names the kind of thing, such as hotel, movie, or restaurant, "
    "use that category and set ambiguous to false.\n"
    "Set ambiguous to true only when the query could reasonably be a search "
    "for more than one kind of thing.\n"
    "A short shared name with no clue, such as Dune alone, is ambiguous.\n"
    'Return JSON only: {{"category": "<category>", "ambiguous": true}}.\n\n'
    "Query:\n{query}"
)

_VISION_PROMPT = (
    "Identify the {entity} shown in this image. Return JSON only: "
    '{{"name": "<brand/product/place name or best short description>", '
    '"details": "<one sentence of visible context such as model, location, or text '
    'on the item>"}}. '
    "No markdown, no extra keys."
)

_SUMMARY_PROMPT = (
    "You synthesize an overall review report for this {entity} using ONLY the snippets "
    "below (text pages and video descriptions). Do not invent facts. "
    "Return JSON only:\n"
    '{{"overall_review": "<4-6 sentences covering consensus, split views, and who it suits>", '
    '"overall_sentiment": "positive|negative|mixed", '
    '"themes": ["<up to 5 short theme labels>"], '
    '"pros": ["<up to 4 concrete pros>"], "cons": ["<up to 4 concrete cons>"]}}\n\n'
    "Entity: {label}\n"
    "Snippets ({count}):\n{context}"
)

_QA_PROMPT = (
    "You answer one user question about a {entity} using only the review snippets below. "
    "Be concise (2-3 sentences), cite the strongest signal, and say when evidence is thin.\n\n"
    "Entity: {label}\n"
    "Question: {question}\n\n"
    "Snippets:\n{context}"
)


def _configured(settings: Settings) -> bool:
    return bool(settings.nebius_api_key)


def research_model(settings: Settings) -> str | None:
    return settings.nebius_research_model or settings.nebius_vision_model


async def _chat(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int = 300,
    disable_thinking: bool = False,
    generation_name: str = "nebius.chat",
    prompt_label: str | None = None,
) -> str:
    if not _configured(settings):
        raise RuntimeError("nebius_unconfigured")
    url = f"{settings.nebius_base_url.rstrip('/')}/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if disable_thinking:
        # Hybrid reasoners otherwise spend max_tokens on hidden thinking and
        # return empty or truncated content. Nebius accepts both switches.
        payload["reasoning_effort"] = "none"
        payload["chat_template_kwargs"] = {"thinking": False}
    headers = {"Authorization": f"Bearer {settings.nebius_api_key}"}
    gen_meta = {"prompt_template": prompt_label} if prompt_label else None
    try:
        with observation(
            settings,
            generation_name,
            as_type="generation",
            model=model,
            input=redact_messages(messages),
            metadata=gen_meta,
            model_parameters={
                "max_tokens": max_tokens,
                "temperature": 0.2,
                "disable_thinking": disable_thinking,
            },
        ) as gen:
            resp = await client.post(
                url, json=payload, headers=headers, timeout=settings.request_timeout_sec
            )
            resp.raise_for_status()
            data = resp.json()
            content = str(data["choices"][0]["message"]["content"] or "")
            usage = usage_from_completion(data)
            try:
                gen.update(output=content, usage_details=usage)
            except (AttributeError, TypeError, ValueError):
                pass
            return content
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="nebius").inc()
        logger.warning(
            "nebius_chat_failed",
            extra={"extra_fields": {"error": str(exc), "model": model}},
        )
        raise


def _normalize_category(value: str) -> Category | None:
    cleaned = value.strip().lower().replace("_", " ")
    if cleaned in {"news / facts", "news/facts", "facts"}:
        cleaned = "news"
    if cleaned in {"multiple", "unknown", "none", "n/a", "unclear", ""}:
        return None
    try:
        return Category(cleaned)
    except ValueError:
        return None


def parse_category_choice(raw: str) -> Category | None:
    """Read one category from a classifier reply. Several matches means no category."""
    text = (raw or "").strip()
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
        except (ValueError, TypeError, AttributeError):
            data = None
        if isinstance(data, dict):
            if data.get("ambiguous") is True:
                return None
            listed = data.get("categories")
            if isinstance(listed, list):
                found: list[Category] = []
                for item in listed:
                    parsed = _normalize_category(str(item))
                    if parsed is not None and parsed not in found:
                        found.append(parsed)
                return found[0] if len(found) == 1 else None
            extras = data.get("also_plausible") or data.get("alternatives") or []
            if isinstance(extras, list) and any(
                _normalize_category(str(item)) is not None for item in extras
            ):
                return None
            return _normalize_category(str(data.get("category") or ""))
    return _normalize_category(text.strip("`").splitlines()[0])


async def classify_category(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    query: str,
) -> Category | None:
    """Label a search with one category, or None when several categories fit."""
    model = research_model(settings)
    if not model:
        raise RuntimeError("nebius_unconfigured")
    prompt = _CATEGORY_PROMPT.format(query=query.strip()[:800])
    messages = [{"role": "user", "content": prompt}]
    raw = await _chat(
        settings,
        client,
        model=model,
        messages=messages,
        max_tokens=40,
        disable_thinking=True,
        generation_name="nebius.category",
        prompt_label="category",
    )
    return parse_category_choice(raw)


def parse_vision_label(raw: str, *, category: str) -> str | None:
    """Extract the entity name from a vision-model JSON-ish reply."""
    text = (raw or "").strip()
    if not text:
        return None
    name: str | None = None
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            name = str(data.get("name") or "").strip() or None
            details = str(data.get("details") or "").strip()
            if name and details:
                return f"{name} {details}".strip()[:200]
        except (ValueError, TypeError):
            pass
    if name:
        return name[:200]
    cleaned = text.strip("`").splitlines()[0].strip()
    if not cleaned or cleaned.lower() in {"unknown", "none", "n/a"}:
        return None
    return cleaned[:200]


async def describe_image(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    image_base64: str,
    category: str,
    hint: str | None = None,
) -> str | None:
    """Recognize the entity in an uploaded image via a Nebius vision model."""
    model = settings.nebius_vision_model
    prompt = _VISION_PROMPT.format(entity=category)
    if hint:
        prompt += f" User hint: {hint}."
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"},
                },
            ],
        }
    ]
    raw = await _chat(
        settings,
        client,
        model=model,
        messages=messages,
        max_tokens=150,
        generation_name="nebius.vision",
        prompt_label="vision",
    )
    return parse_vision_label(raw, category=category)


def parse_review_summary(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    overall = str(data.get("overall_review") or "").strip()
    if not overall:
        return None
    sentiment = str(data.get("overall_sentiment") or "mixed").lower()
    if sentiment not in {"positive", "negative", "mixed"}:
        sentiment = "mixed"
    themes = [str(t) for t in (data.get("themes") or []) if t][:5]
    pros = [str(p) for p in (data.get("pros") or []) if p][:4]
    cons = [str(c) for c in (data.get("cons") or []) if c][:4]
    return {
        "overall_review": overall[:1200],
        "overall_sentiment": sentiment,
        "themes": themes,
        "pros": pros,
        "cons": cons,
    }


async def summarize_reviews(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    label: str,
    category: str,
    context_snippets: list[str],
    tavily_answer: str = "",
) -> dict[str, Any] | None:
    """Roll up extracted review snippets into one overall summary (Nebius research model)."""
    model = research_model(settings)
    if not model or not _configured(settings):
        raise RuntimeError("nebius_unconfigured")
    lines: list[str] = []
    if tavily_answer.strip():
        lines.append(f"- [web overview] {tavily_answer.strip()[:400]}")
    for snip in context_snippets:
        s = (snip or "").strip()
        if s:
            lines.append(f"- {s[:500]}")
    if not lines:
        return None
    context = "\n".join(lines[:16])
    prompt = _SUMMARY_PROMPT.format(
        entity=category, label=label, count=len(lines), context=context
    )
    messages = [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
    raw = await _chat(
        settings,
        client,
        model=model,
        messages=messages,
        max_tokens=550,
        disable_thinking=True,
        generation_name="nebius.summary",
        prompt_label="summary",
    )
    return parse_review_summary(raw)


async def answer_question(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    question: str,
    label: str,
    category: str,
    context_snippets: list[str],
) -> str | None:
    """Grounded answer to a user question using the research model."""
    model = research_model(settings)
    if not model:
        raise RuntimeError("nebius_research_model_unconfigured")
    context = "\n".join(f"- {s[:420]}" for s in context_snippets[:10]) or "- (no snippets)"
    prompt = _QA_PROMPT.format(
        entity=category, label=label, question=question, context=context
    )
    messages = [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
    raw = await _chat(
        settings,
        client,
        model=model,
        messages=messages,
        max_tokens=300,
        disable_thinking=True,
        generation_name="nebius.qa",
        prompt_label="qa",
    )
    answer = raw.strip()
    return answer or None
