import base64
import json
import logging
import re
import time
from typing import Any

import httpx

from app.api.schemas import Category
from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import (
    cost_details_for,
    finish_observation,
    observation,
    redact_messages,
    usage_from_completion,
)
from app.observability.prompt_sync import prompt_generation_fields
from app.prompts import (
    CATEGORY_PROMPT,
    QA_PROMPT,
    SUMMARY_PROMPT,
    VISION_PROMPT,
    prompt_name_for_label,
)

logger = logging.getLogger(__name__)

_CATEGORY_PROMPT = CATEGORY_PROMPT
_VISION_PROMPT = VISION_PROMPT
_SUMMARY_PROMPT = SUMMARY_PROMPT
_QA_PROMPT = QA_PROMPT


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
    gen_meta: dict[str, Any] = {"release": settings.langfuse_release}
    if prompt_label:
        gen_meta["prompt_template"] = prompt_label
    prompt_name = prompt_name_for_label(prompt_label)
    prompt_obj = None
    if prompt_name:
        linked, prompt_obj = prompt_generation_fields(settings, prompt_name)
        gen_meta.update(linked)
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
            prompt=prompt_obj,
        ) as gen:
            started = time.perf_counter()
            try:
                resp = await client.post(
                    url, json=payload, headers=headers, timeout=settings.request_timeout_sec
                )
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise ValueError("nebius_message_content")
                finish_observation(
                    gen,
                    started=started,
                    output=content,
                    metadata=gen_meta,
                    usage_details=usage_from_completion(data),
                    cost_details=cost_details_for(settings, data),
                )
                return content
            except Exception:
                finish_observation(gen, started=started, metadata=gen_meta)
                raise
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


def _strip_data_url(image_base64: str) -> str:
    raw = (image_base64 or "").strip()
    if raw.startswith("data:") and "," in raw:
        return raw.split(",", 1)[1].strip()
    return raw


def _sniff_image_mime(image_bytes: bytes) -> str | None:
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"GIF87a") or image_bytes.startswith(b"GIF89a"):
        return "image/gif"
    if len(image_bytes) >= 12 and image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_data_url(image_base64: str) -> str:
    """Build a data URL whose MIME type matches the decoded image bytes."""
    payload = _strip_data_url(image_base64)
    try:
        decoded = base64.b64decode(payload, validate=False)
    except (ValueError, TypeError):
        decoded = b""
    mime = _sniff_image_mime(decoded) or "image/jpeg"
    return f"data:{mime};base64,{payload}"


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
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
    if not cleaned or cleaned.lower() in {"unknown", "none", "n/a"}:
        return None
    if cleaned.startswith("{") or cleaned.startswith("["):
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
                    "image_url": {"url": image_data_url(image_base64)},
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
        disable_thinking=True,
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
    overall = data.get("overall_review")
    if not isinstance(overall, str) or not overall.strip():
        return None
    sentiment = str(data.get("overall_sentiment") or "mixed").lower()
    if sentiment not in {"positive", "negative", "mixed"}:
        sentiment = "mixed"
    sections = {}
    for key, limit in (("themes", 5), ("pros", 4), ("cons", 4)):
        items = data.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            return None
        sections[key] = [item.strip() for item in items if item.strip()][:limit]
    return {
        "overall_review": overall.strip()[:1200],
        "overall_sentiment": sentiment,
        **sections,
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
