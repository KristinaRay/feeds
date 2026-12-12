import json
import logging
import re
from typing import Any

import httpx

from app.config import Settings
from app.observability import metrics

logger = logging.getLogger(__name__)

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
    try:
        resp = await client.post(
            url, json=payload, headers=headers, timeout=settings.request_timeout_sec
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data["choices"][0]["message"]["content"] or "")
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="nebius").inc()
        logger.warning(
            "nebius_chat_failed",
            extra={"extra_fields": {"error": str(exc), "model": model}},
        )
        raise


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
    raw = await _chat(settings, client, model=model, messages=messages, max_tokens=150)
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
            lines.append(f"- {s[:320]}")
    if not lines:
        return None
    context = "\n".join(lines[:14])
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
    context = "\n".join(f"- {s[:300]}" for s in context_snippets[:8]) or "- (no snippets)"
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
    )
    answer = raw.strip()
    return answer or None
