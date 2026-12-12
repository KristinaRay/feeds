import base64

import pytest

from app.api.schemas import Category, ContentItem, InputMode, ReviewFlowRequest
from app.clients.gmaps import maps_search_url, maps_static_preview_url, parse_place
from app.clients.nebius import (
    answer_question,
    describe_image,
    parse_review_summary,
    parse_vision_label,
    summarize_reviews,
)
from app.clients.oriane import build_contents_search_body, content_permalink
from app.clients.tavily import classify_url
from app.config import Settings
from app.pipeline.query_resolver import label_from_url, resolve_query
from app.pipeline.review_orchestrator import run_review_flow
from app.pipeline.summarize import (
    answer_question_extractive,
    apply_ai_summary,
    build_combined_results,
    build_summary,
    filter_video_sources,
    parse_oriane_video_results,
    parse_tavily_results,
    tiktok_cover_from_html,
)


def test_classify_video_url():
    assert classify_url("https://www.youtube.com/watch?v=abc") == "video"
    assert classify_url("https://example.com/review") == "text"


def test_resolve_text_query():
    req = ReviewFlowRequest(
        category=Category.hotel,
        input_mode=InputMode.text,
        text="Riverside Inn",
    )
    resolved = resolve_query(req)
    assert "Riverside Inn" in resolved.general_query
    assert resolved.image_query_inferred is False


def test_resolve_image_inferred():
    req = ReviewFlowRequest(
        category=Category.bank,
        input_mode=InputMode.image,
        image_base64=base64.b64encode(b"fake").decode(),
    )
    resolved = resolve_query(req)
    assert resolved.image_query_inferred is True
    assert "bank" in resolved.general_query.lower()


def test_resolve_image_with_vision_label():
    req = ReviewFlowRequest(
        category=Category.product,
        input_mode=InputMode.image,
        image_base64=base64.b64encode(b"fake").decode(),
    )
    resolved = resolve_query(req, vision_label="Acme X100 Camera")
    assert resolved.image_query_inferred is False
    assert resolved.vision_label == "Acme X100 Camera"
    assert "Acme X100 Camera" in resolved.general_query


def test_resolve_image_hint_not_inferred():
    req = ReviewFlowRequest(
        category=Category.bank,
        input_mode=InputMode.image,
        image_base64=base64.b64encode(b"fake").decode(),
        text_hint="Zeta Bank card",
    )
    resolved = resolve_query(req)
    assert resolved.image_query_inferred is False
    assert "Zeta Bank card" in resolved.general_query


def test_label_from_url():
    assert (
        label_from_url("https://www.tripadvisor.com/Hotel_Review-g123-Riverside_Inn.html")
        == "Hotel g123 Riverside Inn"
    ) or label_from_url(
        "https://www.tripadvisor.com/Hotel_Review-g123-Riverside_Inn.html"
    ).endswith("Riverside Inn")
    assert "amazon" in label_from_url("https://amazon.com")
    assert label_from_url("https://example.com")


def test_resolve_url_query():
    req = ReviewFlowRequest(
        category=Category.restaurant,
        input_mode=InputMode.url,
        url="https://www.yelp.com/biz/blue-finch-bistro-portland",
    )
    resolved = resolve_query(req)
    assert "blue finch bistro" in resolved.general_query.lower()
    assert "restaurant reviews" in resolved.general_query
    assert resolved.image_query_inferred is False


def test_resolve_new_categories():
    for et in (Category.movie, Category.course, Category.app):
        req = ReviewFlowRequest(
            category=et,
            input_mode=InputMode.text,
            text="Demo Name",
        )
        resolved = resolve_query(req)
        assert f"{et.value} reviews" in resolved.general_query


def test_resolve_query_with_question():
    req = ReviewFlowRequest(
        category=Category.hotel,
        input_mode=InputMode.text,
        text="Riverside Inn",
        question="Is it good for kids?",
    )
    resolved = resolve_query(req)
    assert "kids" in resolved.general_query
    assert "kids" not in resolved.video_query


def test_parse_vision_label():
    assert parse_vision_label(
        '```json\n{"name": "Acme Card", "details": "gold travel card"}\n```',
        category="bank",
    ) == "Acme Card gold travel card"
    assert parse_vision_label('{"name": "Orbit Lamp"}', category="product") == "Orbit Lamp"
    assert parse_vision_label("Orbit Lamp", category="product") == "Orbit Lamp"
    assert parse_vision_label("", category="product") is None
    assert parse_vision_label("unknown", category="product") is None


def test_answer_question_extractive():
    sources = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Family stay",
                    "url": "https://a.com",
                    "content": "Great pool and kids club for families.",
                },
                {
                    "title": "Business",
                    "url": "https://b.com",
                    "content": "Fast wifi in the lobby.",
                },
            ]
        },
        tag="t",
    )
    answer = answer_question_extractive("is it good for kids?", sources)
    assert answer and "kids" in answer.lower()
    assert answer_question_extractive("wifi speed?", sources)
    assert answer_question_extractive("???", sources) is None


def test_maps_search_url():
    url = maps_search_url("Harbor Quay Inn")
    assert url.startswith("https://www.google.com/maps/search/")


def test_maps_static_preview_url():
    url = maps_static_preview_url("test-key", "Harbor Quay Inn")
    assert "maps.googleapis.com/maps/api/staticmap" in url
    assert "test-key" in url
    assert "Harbor%20Quay%20Inn" in url


def test_parse_place():
    data = {
        "places": [
            {
                "id": "ChIJfake",
                "displayName": {"text": "Harbor Quay Inn"},
                "formattedAddress": "1 Pier Rd",
                "rating": 4.3,
                "userRatingCount": 812,
                "googleMapsUri": "https://maps.google.com/?cid=fake",
            }
        ]
    }
    place = parse_place(data, query="Harbor Quay Inn", api_key="k")
    assert place is not None
    assert place.name == "Harbor Quay Inn"
    assert place.rating == 4.3
    assert place.maps_url == "https://maps.google.com/?cid=fake"
    assert place.embed_url and "place_id:ChIJfake" in place.embed_url
    assert place.static_map_url and "staticmap" in place.static_map_url
    no_key = parse_place(data, query="Harbor Quay Inn", api_key=None)
    assert no_key is not None and no_key.embed_url is None
    assert no_key.static_map_url is None
    assert parse_place({"places": []}, query="x", api_key="k") is None


def test_parse_tavily_results():
    data = {
        "results": [
            {"title": "Review", "url": "https://a.com", "content": "Solid service"},
            {"title": "Clip", "url": "https://youtu.be/x", "content": "Video tour"},
        ]
    }
    sources = parse_tavily_results(data, tag="t")
    assert len(sources) == 2
    assert {s.kind for s in sources} == {"text", "video"}


def test_oriane_content_permalink():
    assert (
        content_permalink("youtube", "abc123") == "https://www.youtube.com/watch?v=abc123"
    )
    assert (
        content_permalink("tiktok", "999", handle="@creator")
        == "https://www.tiktok.com/@creator/video/999"
    )


def test_build_contents_search_body_adds_review_variant():
    body = build_contents_search_body("Harbor Hotel")
    cap = body["filters"]["caption"]["includesFuzzy"]["values"]
    assert "Harbor Hotel" in cap
    assert "Harbor Hotel review" in cap
    assert body["filters"]["format"]["includes"] == ["video"]


def test_parse_oriane_video_results():
    payload = {
        "data": {
            "results": [
                {
                    "id": "cnt_test123456789012345678901234",
                    "platform": "youtube",
                    "platformId": "dQw4w9WgXcQ",
                    "profileHandle": "channel",
                    "profileDisplayName": "Reviewer",
                    "title": "Honest review",
                    "caption": "Great product overall",
                    "format": "video",
                }
            ]
        }
    }
    rows = parse_oriane_video_results(payload, limit=5)
    assert len(rows) == 1
    assert rows[0].kind == "video"
    assert rows[0].provider == "oriane"
    assert rows[0].url and "youtube.com" in rows[0].url


def test_parse_oriane_video_results_keeps_instagram_and_tiktok_thumbnails():
    payload = {
        "data": {
            "results": [
                {
                    "id": "cnt_tiktok",
                    "platform": "tiktok",
                    "platformId": "7660477531518291208",
                    "profileHandle": "travelask.world",
                    "caption": "Harbor walkthrough",
                    "format": "video",
                    "thumbnailMediaUrl": (
                        "https://social-catalog-static.oriane.xyz/"
                        "oriane-contents/tiktok/7660477531518291208/thumbnail.webp"
                    ),
                },
                {
                    "id": "cnt_instagram",
                    "platform": "instagram",
                    "platformId": "Dcf8vmOtkIQ",
                    "profileHandle": "creator",
                    "caption": "Stay recap",
                    "format": "video",
                    "thumbnailMediaUrl": (
                        "https://social-catalog-static.oriane.xyz/"
                        "oriane-contents/instagram/Dcf8vmOtkIQ/thumbnail.webp"
                    ),
                },
                {
                    "id": "cnt_bad_thumb",
                    "platform": "instagram",
                    "platformId": "badthumb",
                    "profileHandle": "creator",
                    "caption": "No usable cover",
                    "format": "video",
                    "thumbnailMediaUrl": "javascript:alert(1)",
                },
            ]
        }
    }
    rows = parse_oriane_video_results(payload, limit=5)
    assert rows[0].thumbnail_url == (
        "https://social-catalog-static.oriane.xyz/"
        "oriane-contents/tiktok/7660477531518291208/thumbnail.webp"
    )
    assert rows[1].thumbnail_url == (
        "https://social-catalog-static.oriane.xyz/"
        "oriane-contents/instagram/Dcf8vmOtkIQ/thumbnail.webp"
    )
    assert rows[2].thumbnail_url is None


def test_filter_video_sources():
    sources = parse_tavily_results(
        {
            "results": [
                {"title": "Text", "url": "https://example.com/a", "content": "ok"},
                {"title": "Vid", "url": "https://youtu.be/x", "content": "clip"},
            ]
        },
        tag="t",
    )
    videos = filter_video_sources(sources)
    assert len(videos) == 1
    assert videos[0].kind == "video"


def test_build_combined_results_table():
    sources = parse_tavily_results(
        {
            "results": [
                {"title": "Review A", "url": "https://a.com", "content": "great"},
            ]
        },
        tag="t",
    )
    oriane = [
        ContentItem(id="o1", title="Oriane item", subtitle="Meta blurb", url="https://o.com")
    ]
    oriane_video = parse_oriane_video_results(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_aaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                        "platform": "youtube",
                        "platformId": "xyz",
                        "profileHandle": "c",
                        "caption": "clip",
                        "format": "video",
                    }
                ]
            }
        },
        limit=1,
    )
    sources.extend(oriane_video)
    rows = build_combined_results(sources, oriane)
    assert len(rows) == 3
    assert rows[0].provider == "tavily"
    assert rows[1].provider == "oriane" and rows[1].kind == "video"
    assert rows[2].provider == "oriane" and rows[2].kind == "metadata"


def test_tiktok_cover_from_html_decodes_escaped_cover_url():
    html = (
        '{"id":"7436139740006747438","video":{"cover":'
        '"https:\\u002F\\u002Fp16.tiktokcdn.com\\u002Fcover.jpeg"}}'
    )
    assert tiktok_cover_from_html(html) == "https://p16.tiktokcdn.com/cover.jpeg"
    assert tiktok_cover_from_html("<html></html>") is None


def test_build_combined_results_keeps_video_thumbnails():
    oriane_video = parse_oriane_video_results(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_tiktok",
                        "platform": "tiktok",
                        "platformId": "999",
                        "profileHandle": "@creator",
                        "caption": "clip",
                        "format": "video",
                        "thumbnailMediaUrl": "https://cdn.example.com/tiktok/999.webp",
                    }
                ]
            }
        },
        limit=1,
    )
    rows = build_combined_results(oriane_video, None)
    assert len(rows) == 1
    assert rows[0].kind == "video"
    assert rows[0].thumbnail_url == "https://cdn.example.com/tiktok/999.webp"


class _FakeNebiusResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self._content}}]}


class _RecordingNebiusClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.payloads: list[dict] = []

    async def post(self, url, json=None, headers=None, timeout=None):
        self.payloads.append(json or {})
        return _FakeNebiusResponse(self.content)


def _research_settings() -> Settings:
    return Settings(
        nebius_api_key="test-key",
        nebius_research_model="deepseek-ai/DeepSeek-V4.1-Flash-1017-fast",
        nebius_vision_model="deepseek-ai/DeepSeek-V4.1-Flash-1017-fast",
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )


@pytest.mark.asyncio
async def test_summarize_reviews_disables_research_model_thinking():
    client = _RecordingNebiusClient(
        '{"overall_review": "Guests like the quiet rooms.", '
        '"overall_sentiment": "positive", "themes": ["quiet"], '
        '"pros": ["Quiet rooms"], "cons": []}'
    )
    result = await summarize_reviews(
        _research_settings(),
        client,
        label="Harbor Quay Inn",
        category="hotel",
        context_snippets=["Quiet rooms and friendly staff."],
        tavily_answer="Guests praise the stay.",
    )
    assert result is not None
    assert client.payloads
    payload = client.payloads[0]
    assert payload["reasoning_effort"] == "none"
    assert payload["chat_template_kwargs"] == {"thinking": False}


@pytest.mark.asyncio
async def test_answer_question_disables_research_model_thinking():
    client = _RecordingNebiusClient("Yes, families mention the kids club.")
    answer = await answer_question(
        _research_settings(),
        client,
        question="Is it good for kids?",
        label="Harbor Quay Inn",
        category="hotel",
        context_snippets=["Great pool and kids club for families."],
    )
    assert answer
    payload = client.payloads[0]
    assert payload["reasoning_effort"] == "none"
    assert payload["chat_template_kwargs"] == {"thinking": False}


@pytest.mark.asyncio
async def test_describe_image_keeps_default_thinking_behavior():
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    label = await describe_image(
        _research_settings(),
        client,
        image_base64="ZmFrZQ==",
        category="product",
    )
    assert label
    payload = client.payloads[0]
    assert "reasoning_effort" not in payload
    assert "chat_template_kwargs" not in payload


def test_parse_review_summary_json():
    raw = (
        '{"overall_review": "Most guests praise service but note noise.", '
        '"overall_sentiment": "mixed", "themes": ["service", "noise"], '
        '"pros": ["Friendly staff"], "cons": ["Loud at night"]}'
    )
    parsed = parse_review_summary(raw)
    assert parsed is not None
    assert "guests" in parsed["overall_review"]
    assert parsed["overall_sentiment"] == "mixed"
    assert len(parsed["pros"]) == 1


def test_apply_ai_summary_marks_generated():
    base = build_summary(
        label="Harbor Hotel",
        category="hotel",
        tavily_general={"answer": "Short tavily blurb."},
        tavily_video=None,
        sources=parse_tavily_results(
            {"results": [{"title": "T", "url": "https://x.com", "content": "great stay"}]},
            tag="g",
        ),
    )
    merged = apply_ai_summary(
        base,
        {
            "overall_review": "AI synthesis across all snippets for the hotel.",
            "overall_sentiment": "positive",
            "themes": ["comfort"],
            "pros": ["Clean rooms"],
            "cons": [],
        },
    )
    assert merged.ai_generated is True
    assert "AI synthesis" in merged.overall_review


def test_build_summary_from_fake_tavily():
    sources = parse_tavily_results(
        {
            "answer": "Guests love the friendly staff and clean rooms.",
            "results": [{"title": "T", "url": "https://x.com", "content": "great stay"}],
        },
        tag="g",
    )
    summary = build_summary(
        label="Harbor Hotel",
        category="hotel",
        tavily_general={"answer": "Guests love the friendly staff."},
        tavily_video=None,
        sources=sources,
    )
    assert summary.overall_sentiment in ("positive", "mixed", "negative")
    assert summary.text_source_count >= 1
    assert summary.overall_review


@pytest.mark.asyncio
async def test_review_flow_fixture_mode(unconfigured_settings: Settings):
    settings = unconfigured_settings
    req = ReviewFlowRequest(
        category=Category.product,
        input_mode=InputMode.text,
        text="Aurora Lamp",
    )
    result = await run_review_flow(settings, req)
    assert result.summary.headline
    assert result.degraded is True
    assert "tavily" in result.degraded_sources
    assert len(result.sources) >= 1
    assert result.presentation.pricing
    assert len(result.links) >= 1
    assert result.place is None


@pytest.mark.asyncio
async def test_review_flow_place_link_no_key(unconfigured_settings: Settings):
    req = ReviewFlowRequest(
        category=Category.hotel,
        input_mode=InputMode.text,
        text="Riverside Inn",
    )
    result = await run_review_flow(unconfigured_settings, req)
    assert result.place is not None
    assert result.place.maps_url and "google.com/maps" in result.place.maps_url
    assert result.place.embed_url is None
    assert "gmaps" not in result.degraded_sources