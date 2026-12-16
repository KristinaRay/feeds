import base64

import pytest

from app.api.schemas import Category, ContentItem, InputMode, ReviewFlowRequest
from app.clients.gmaps import maps_search_url, maps_static_preview_url, parse_place
from app.clients.nebius import (
    answer_question,
    classify_category,
    describe_image,
    parse_category_choice,
    parse_review_summary,
    parse_vision_label,
    summarize_reviews,
)
from app.clients.oriane import build_contents_search_body, content_permalink, fetch_content
from app.clients.tavily import build_search_payload, classify_url
from app.config import Settings
from app.pipeline.query_resolver import classification_text, label_from_url, resolve_query
from app.pipeline.review_orchestrator import run_review_flow
from app.pipeline.summarize import (
    answer_question_extractive,
    apply_ai_summary,
    best_content_image,
    build_combined_results,
    build_summary,
    evidence_lines,
    extract_presentation,
    filter_video_sources,
    parse_oriane_video_results,
    parse_social_reach,
    parse_tavily_results,
    rank_sources,
    source_evidence,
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


def test_resolve_news_category_searches_facts():
    req = ReviewFlowRequest(
        category=Category.news,
        input_mode=InputMode.text,
        text="City budget claim",
    )
    resolved = resolve_query(req)
    query = resolved.general_query.lower()
    assert "city budget claim" in query
    assert "news" in query
    assert "facts" in query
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


def test_request_allows_missing_category():
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Dune")
    assert req.category is None


def test_resolve_without_category_searches_query_itself():
    req = ReviewFlowRequest(
        input_mode=InputMode.text,
        text="Dune",
        question="Is it worth it?",
    )
    resolved = resolve_query(req)
    assert resolved.general_query == "Dune Is it worth it?"
    assert "hotel reviews" not in resolved.general_query
    assert "movie reviews" not in resolved.general_query
    assert resolved.video_query == "Dune video youtube"


def test_resolve_without_category_or_question_uses_input_text():
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Dune")
    resolved = resolve_query(req)
    assert resolved.label == "Dune"
    assert resolved.general_query == "Dune"
    assert resolved.video_query == "Dune video youtube"
    assert "reviews reviews" not in resolved.general_query


def test_resolve_without_category_keeps_image_hint():
    req = ReviewFlowRequest(
        input_mode=InputMode.image,
        image_base64=base64.b64encode(b"fake").decode(),
        text_hint="Dune: Part Two",
    )
    resolved = resolve_query(req)
    assert resolved.general_query == "Dune: Part Two"
    assert resolved.image_query_inferred is False


def test_classification_text_includes_question_and_hint():
    req = ReviewFlowRequest(
        input_mode=InputMode.image,
        image_base64=base64.b64encode(b"fake").decode(),
        text_hint="Dune",
        question="Is it better than the first film?",
    )
    text = classification_text(req, vision_label="Desert poster")
    assert "Desert poster" in text
    assert "Dune" in text
    assert "Is it better than the first film?" in text


def test_parse_category_choice():
    assert parse_category_choice('{"category": "hotel"}') == Category.hotel
    assert parse_category_choice('{"categories": ["hotel"]}') == Category.hotel
    assert parse_category_choice('{"categories": ["book", "movie", "hotel"]}') is None
    assert parse_category_choice('{"category": "movie", "ambiguous": true}') is None
    assert parse_category_choice('{"category": "movie", "ambiguous": false}') == Category.movie
    assert parse_category_choice('{"category": "news / facts"}') == Category.news
    assert parse_category_choice('{"category": "multiple"}') is None
    assert parse_category_choice('{"category": "unknown"}') is None
    assert parse_category_choice("movie") == Category.movie
    assert parse_category_choice("") is None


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
    assert (
        parse_vision_label(
            '{"name":"Harbor Inn","details":"A blue rectangular',
            category="product",
        )
        is None
    )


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


class _FakeOrianeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _RecordingOrianeClient:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[tuple[str, str, dict]] = []

    async def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, {"params": params or {}}))
        return _FakeOrianeResponse(self.payload)

    async def post(self, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append(("POST", url, {"params": params or {}, "json": json or {}}))
        return _FakeOrianeResponse(self.payload)


@pytest.mark.asyncio
async def test_fetch_content_posts_to_contents_search():
    client = _RecordingOrianeClient(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_meta",
                        "platform": "youtube",
                        "platformId": "abc123xyz",
                        "profileHandle": "reviewer",
                        "title": "Harbor Hotel walkthrough",
                        "caption": "Quiet rooms near the pier",
                        "thumbnailMediaUrl": "https://cdn.example.com/harbor.webp",
                        "hashtags": ["hotel", "review"],
                    }
                ]
            }
        }
    )
    settings = Settings(
        oriane_api_base_url="https://connect.oriane.xyz",
        oriane_api_key="test-key",
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )
    items = await fetch_content(settings, client, topic="Harbor Hotel", limit=3)
    assert client.calls
    method, url, extra = client.calls[0]
    assert method == "POST"
    assert url.endswith("/rest/contents/search")
    assert "/content/search" not in url.replace("/rest/contents/search", "")
    assert extra["params"]["limit"] == 3
    assert len(items) == 1
    assert items[0].id == "cnt_meta"
    assert items[0].title == "Harbor Hotel walkthrough"
    assert items[0].subtitle == "Quiet rooms near the pier"
    assert items[0].image_url == "https://cdn.example.com/harbor.webp"
    assert items[0].url == "https://www.youtube.com/watch?v=abc123xyz"
    assert items[0].source == "oriane"
    assert "hotel" in items[0].tags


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
    assert len(rows) == 2
    assert rows[0].provider == "tavily" and rows[0].kind == "text"
    assert rows[1].provider == "oriane" and rows[1].kind == "video"
    assert all(row.kind in {"text", "video"} for row in rows)
    assert all(row.kind != "metadata" for row in rows)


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
async def test_classify_category_prompt_lists_categories_and_multiple():
    client = _RecordingNebiusClient('{"category": "hotel"}')
    chosen = await classify_category(
        _research_settings(),
        client,
        query="Harbor Quay Inn\nQuestion: Is it good for kids?",
    )
    assert chosen == Category.hotel
    payload = client.payloads[0]
    content = payload["messages"][0]["content"]
    text = content if isinstance(content, str) else content[0]["text"]
    assert "Harbor Quay Inn" in text
    assert "ambiguous" in text
    assert "hotel" in text
    assert "movie" in text
    assert "more than one kind" in text
    assert payload["reasoning_effort"] == "none"


@pytest.mark.asyncio
async def test_missing_category_uses_inferred_hotel(unconfigured_settings: Settings, monkeypatch):
    async def fake_classify(*args, **kwargs):
        return Category.hotel

    monkeypatch.setattr("app.pipeline.review_orchestrator.nebius.classify_category", fake_classify)
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Harbor Quay Inn")
    result = await run_review_flow(unconfigured_settings, req)
    assert result.category == Category.hotel
    assert result.place is not None


@pytest.mark.asyncio
async def test_missing_category_stays_open_when_several_fit(
    unconfigured_settings: Settings, monkeypatch
):
    async def fake_classify(*args, **kwargs):
        return None

    monkeypatch.setattr("app.pipeline.review_orchestrator.nebius.classify_category", fake_classify)
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Dune")
    result = await run_review_flow(unconfigured_settings, req)
    assert result.category is None
    assert result.place is None
    assert result.query_label == "Dune"


@pytest.mark.asyncio
async def test_ambiguous_category_keeps_unlabeled_trace_metadata(
    unconfigured_settings: Settings, monkeypatch
):
    updates: list[dict] = []

    def capture(_trace, **fields):
        updates.append(fields)

    async def fake_classify(*args, **kwargs):
        return None

    monkeypatch.setattr("app.pipeline.review_orchestrator.nebius.classify_category", fake_classify)
    monkeypatch.setattr("app.pipeline.review_orchestrator.update_trace", capture)
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Dune")
    result = await run_review_flow(unconfigured_settings, req)
    assert result.category is None
    category_updates = [
        item["metadata"]["category"]
        for item in updates
        if isinstance(item.get("metadata"), dict) and "category" in item["metadata"]
    ]
    assert category_updates
    assert category_updates[-1] == "unlabeled"
    assert "subject" not in category_updates


@pytest.mark.asyncio
async def test_inferred_category_updates_trace_metadata(
    unconfigured_settings: Settings, monkeypatch
):
    updates: list[dict] = []

    def capture(_trace, **fields):
        updates.append(fields)

    async def fake_classify(*args, **kwargs):
        return Category.hotel

    monkeypatch.setattr("app.pipeline.review_orchestrator.nebius.classify_category", fake_classify)
    monkeypatch.setattr("app.pipeline.review_orchestrator.update_trace", capture)
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Harbor Quay Inn")
    result = await run_review_flow(unconfigured_settings, req)
    assert result.category == Category.hotel
    category_updates = [
        item["metadata"]["category"]
        for item in updates
        if isinstance(item.get("metadata"), dict) and "category" in item["metadata"]
    ]
    assert "hotel" in category_updates


@pytest.mark.asyncio
async def test_explicit_category_skips_classification(
    unconfigured_settings: Settings, monkeypatch
):
    async def fake_classify(*args, **kwargs):
        raise AssertionError("classification should not run when category is supplied")

    monkeypatch.setattr("app.pipeline.review_orchestrator.nebius.classify_category", fake_classify)
    req = ReviewFlowRequest(
        category=Category.movie,
        input_mode=InputMode.text,
        text="Dune",
    )
    result = await run_review_flow(unconfigured_settings, req)
    assert result.category == Category.movie


@pytest.mark.asyncio
async def test_describe_image_disables_thinking_so_content_is_returned():
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    label = await describe_image(
        _research_settings(),
        client,
        image_base64="ZmFrZQ==",
        category="product",
    )
    assert label
    payload = client.payloads[0]
    assert payload["reasoning_effort"] == "none"
    assert payload["chat_template_kwargs"] == {"thinking": False}


def _vision_image_url(payload: dict) -> str:
    content = payload["messages"][0]["content"]
    for part in content:
        if isinstance(part, dict) and part.get("type") == "image_url":
            return str(part["image_url"]["url"])
    raise AssertionError("vision payload missing image_url")


@pytest.mark.asyncio
async def test_describe_image_declares_png_mime_type():
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"png-bytes").decode()
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    await describe_image(
        _research_settings(),
        client,
        image_base64=png_b64,
        category="product",
    )
    url = _vision_image_url(client.payloads[0])
    assert url.startswith("data:image/png;base64,")
    assert url.endswith(png_b64)


@pytest.mark.asyncio
async def test_describe_image_declares_jpeg_mime_type():
    jpeg_b64 = base64.b64encode(b"\xff\xd8\xff" + b"jpeg-bytes").decode()
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    await describe_image(
        _research_settings(),
        client,
        image_base64=jpeg_b64,
        category="product",
    )
    url = _vision_image_url(client.payloads[0])
    assert url.startswith("data:image/jpeg;base64,")
    assert url.endswith(jpeg_b64)


@pytest.mark.asyncio
async def test_describe_image_declares_webp_mime_type():
    webp_b64 = base64.b64encode(b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"webp-bytes").decode()
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    await describe_image(
        _research_settings(),
        client,
        image_base64=webp_b64,
        category="product",
    )
    url = _vision_image_url(client.payloads[0])
    assert url.startswith("data:image/webp;base64,")
    assert url.endswith(webp_b64)


@pytest.mark.asyncio
async def test_describe_image_strips_existing_data_url_prefix():
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"png-bytes").decode()
    client = _RecordingNebiusClient('{"name": "Orbit Lamp", "details": "desk lamp"}')
    await describe_image(
        _research_settings(),
        client,
        image_base64=f"data:image/jpeg;base64,{png_b64}",
        category="product",
    )
    url = _vision_image_url(client.payloads[0])
    assert url.startswith("data:image/png;base64,")
    assert url.endswith(png_b64)
    assert "data:image/jpeg;base64,data:" not in url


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


def test_build_summary_without_sources_does_not_invent_feedback():
    summary = build_summary(
        label="are there aliens on Alpha Centaur?",
        category="news",
        tavily_general=None,
        tavily_video=None,
        sources=[],
    )
    assert summary.overall_sentiment == "neutral"
    assert summary.pros == []
    assert summary.cons == []
    assert summary.themes == []
    assert summary.ai_generated is False
    assert "No review sources were found" in summary.overall_review
    assert "friendly staff" not in summary.overall_review.lower()
    assert "Mixed feedback" not in " ".join(summary.cons)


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
async def test_review_flow_does_not_use_or_report_mobbin(unconfigured_settings: Settings):
    req = ReviewFlowRequest(
        category=Category.product,
        input_mode=InputMode.text,
        text="Aurora Lamp",
    )
    result = await run_review_flow(unconfigured_settings, req)
    assert "mobbin" not in result.degraded_sources
    assert result.reference.source != "mobbin"
    dumped = result.model_dump()
    assert "mobbin" not in str(dumped).lower()


@pytest.mark.asyncio
async def test_oriane_videos_keep_source_available_when_metadata_fetch_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(
        oriane_api_base_url="https://oriane.test",
        oriane_api_key="test",
        tavily_api_key=None,
        nebius_api_key=None,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )

    async def fail_metadata(*_a, **_k):
        raise RuntimeError("oriane metadata unavailable")

    async def fake_videos(*_a, **_k):
        return {
            "data": {
                "results": [
                    {
                        "id": "cnt_ok",
                        "platform": "youtube",
                        "platformId": "abc123xyz",
                        "profileHandle": "reviewer",
                        "title": "Moon claim review",
                        "caption": "No evidence of aliens on the Moon.",
                        "format": "video",
                    }
                ]
            }
        }

    monkeypatch.setattr("app.pipeline.review_orchestrator.oriane.fetch_content", fail_metadata)
    monkeypatch.setattr("app.pipeline.review_orchestrator.oriane.search_videos", fake_videos)

    req = ReviewFlowRequest(
        category=Category.news,
        input_mode=InputMode.text,
        text="are there aliens on the Moon?",
    )
    result = await run_review_flow(settings, req)
    assert "oriane" not in result.degraded_sources
    assert "oriane_videos" not in result.degraded_sources
    assert any(src.provider == "oriane" for src in result.sources)
    assert "mobbin" not in result.degraded_sources


@pytest.mark.asyncio
async def test_oriane_metadata_failure_is_recorded_when_videos_succeed(
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(
        oriane_api_base_url="https://oriane.test",
        oriane_api_key="test",
        tavily_api_key=None,
        nebius_api_key=None,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )

    async def fail_metadata(*_a, **_k):
        raise RuntimeError("oriane metadata unavailable")

    async def fake_videos(*_a, **_k):
        return {
            "data": {
                "results": [
                    {
                        "id": "cnt_ok",
                        "platform": "youtube",
                        "platformId": "abc123xyz",
                        "profileHandle": "reviewer",
                        "title": "Moon claim review",
                        "caption": "No evidence of aliens on the Moon.",
                        "format": "video",
                    }
                ]
            }
        }

    monkeypatch.setattr("app.pipeline.review_orchestrator.oriane.fetch_content", fail_metadata)
    monkeypatch.setattr("app.pipeline.review_orchestrator.oriane.search_videos", fake_videos)

    req = ReviewFlowRequest(
        category=Category.news,
        input_mode=InputMode.text,
        text="are there aliens on the Moon?",
    )
    result = await run_review_flow(settings, req)
    assert "oriane_metadata" in result.degraded_sources
    assert result.degraded is True
    assert "oriane" not in result.degraded_sources
    assert "oriane_videos" not in result.degraded_sources
    assert any(src.provider == "oriane" for src in result.sources)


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
    assert result.sources == []
    assert result.presentation.pricing is None
    assert result.presentation.conditions is None
    assert result.summary.top_positive == []
    assert result.summary.top_negative == []
    assert result.links == []
    assert result.place is None
    assert result.summary.overall_sentiment == "neutral"
    assert result.summary.pros == []
    assert result.summary.cons == []
    assert result.summary.ai_generated is False
    assert "No review sources were found" in result.summary.overall_review
    assert "friendly staff" not in result.summary.overall_review.lower()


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


class _RecordingTavilyClient:
    def __init__(self) -> None:
        self.timeouts: list[object] = []

    async def post(self, url, json=None, headers=None, timeout=None):
        self.timeouts.append(timeout)

        class _Resp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"results": [], "answer": ""}

        return _Resp()


@pytest.mark.asyncio
async def test_tavily_search_waits_long_enough_for_news_results():
    from app.clients.tavily import search

    client = _RecordingTavilyClient()
    settings = Settings(
        tavily_api_key="test-key",
        request_timeout_sec=8.0,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )
    await search(
        settings,
        client,
        query="are there aliens on Alpha Centaur? news facts",
        max_results=5,
        topic="news",
    )
    assert client.timeouts
    assert float(client.timeouts[0]) >= 20


def test_tavily_search_payload_requests_public_metadata():
    payload = build_search_payload("Dune reviews", max_results=5, api_key="test-key")
    assert payload["include_images"] is True
    assert payload["include_image_descriptions"] is True
    assert payload["include_favicon"] is True
    assert payload["include_published_date"] is True
    assert payload["include_raw_content"] is False
    assert payload["max_results"] == 5


def test_best_content_image_skips_icons():
    url = best_content_image(
        [
            {"url": "https://cdn.example.com/favicon.ico", "score": 9},
            {"url": "https://cdn.example.com/logo.svg", "score": 8},
            {"url": "https://images.example.com/poster.jpg", "score": 2},
        ]
    )
    assert url == "https://images.example.com/poster.jpg"
    assert best_content_image(["javascript:alert(1)"]) is None


def test_parse_tavily_results_keeps_relevance_date_and_image():
    sources = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Dune: Part Two | Rotten Tomatoes",
                    "url": "https://www.rottentomatoes.com/m/dune_part_two",
                    "content": "Critics praise the sequel.",
                    "score": 0.84,
                    "published_date": "Fri, 16 Feb 2024 00:00:00 GMT",
                    "favicon": "https://www.rottentomatoes.com/favicon.ico",
                    "images": [
                        {"url": "https://www.rottentomatoes.com/icon.svg", "score": 3},
                        {
                            "url": "https://images.example.com/dune-poster.jpg",
                            "description": "Desert poster",
                            "score": 1,
                        },
                    ],
                }
            ]
        },
        tag="gen",
    )
    assert len(sources) == 1
    src = sources[0]
    assert src.relevance_score == 0.84
    assert src.published_at == "Fri, 16 Feb 2024 00:00:00 GMT"
    assert src.favicon_url == "https://www.rottentomatoes.com/favicon.ico"
    assert src.image_url == "https://images.example.com/dune-poster.jpg"


def test_parse_oriane_video_results_keeps_public_engagement_metadata():
    rows = parse_oriane_video_results(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_meta",
                        "platform": "youtube",
                        "platformType": "video",
                        "platformId": "abc123xyz",
                        "profileHandle": "cinemawins",
                        "profileDisplayName": "CinemaWins",
                        "profileVerified": True,
                        "profileFollowersCount": 2284000,
                        "profilePictureUrl": "https://cdn.example.com/avatar.webp",
                        "title": "Everything GREAT About Dune: Part Two!",
                        "caption": "A glowing recap of the sequel.",
                        "captionLanguage": "en",
                        "publishedAt": "2026-12-11T00:00:00.000Z",
                        "viewsCount": 361539,
                        "likesCount": 7614,
                        "commentsCount": 420,
                        "sharesCount": 88,
                        "interactionsCount": 8122,
                        "engagementRatePerViews": 2.17,
                        "commentsGlobalSentimentPolarity": 0.62,
                        "commentsGlobalSentimentPolarityConfidence": 0.81,
                        "hashtags": ["#dune", "dune2"],
                        "thumbnailMediaUrl": "https://cdn.example.com/thumb.webp",
                        "media": [
                            {
                                "type": "video",
                                "duration": 2390,
                                "transcript": (
                                    "The sequel pays off the first film with more action."
                                ),
                            }
                        ],
                        "popularComments": [
                            {
                                "content": "@friend",
                                "likesCount": 900,
                            },
                            {
                                "content": "It is a significant step up from the first film.",
                                "likesCount": 80,
                            },
                            {
                                "content": "The sandworm ride is the highlight.",
                                "likesCount": 12,
                            },
                        ],
                        "profileEmails": ["private@example.com"],
                        "profileBio": "Do not surface this bio.",
                    }
                ]
            }
        },
        limit=5,
    )
    src = rows[0]
    assert src.platform == "youtube"
    assert src.author_name == "CinemaWins"
    assert src.author_handle == "cinemawins"
    assert src.author_verified is True
    assert src.author_followers == 2284000
    assert src.views_count == 361539
    assert src.likes_count == 7614
    assert src.comments_count == 420
    assert src.duration_sec == 2390
    assert src.hashtags == ["dune", "dune2"]
    assert src.engagement_rate == 2.17
    assert src.comment_sentiment == 0.62
    assert src.transcript_excerpt and "more action" in src.transcript_excerpt
    assert src.popular_comments == [
        "It is a significant step up from the first film.",
        "The sandworm ride is the highlight.",
    ]
    assert "private@example.com" not in (src.snippet or "")
    assert "Do not surface" not in (src.snippet or "")


def test_parse_social_reach_reads_aggregations():
    reach = parse_social_reach(
        {
            "data": {
                "aggregations": {
                    "totalViewsCount": 171526776,
                    "averageViewsCount": 128580.7,
                    "totalLikesCount": 11043947,
                    "totalInteractionsCount": 11714150,
                    "averageEngagementRatePerViews": 4.81,
                },
                "results": [],
            }
        },
        sources=[],
    )
    assert reach is not None
    assert reach.total_views == 171526776
    assert reach.total_likes == 11043947
    assert reach.average_engagement == 4.81


def test_rank_sources_prefers_relevance_engagement_and_label_match():
    weak = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Unrelated travel notes",
                    "url": "https://example.com/a",
                    "content": "A quiet afternoon.",
                    "score": 0.1,
                }
            ]
        },
        tag="a",
    )[0]
    strong = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Dune: Part Two review",
                    "url": "https://example.com/b",
                    "content": "Critics say the sequel is stronger.",
                    "score": 0.9,
                    "published_date": "Fri, 16 Feb 2024 00:00:00 GMT",
                }
            ]
        },
        tag="b",
    )[0]
    ranked = rank_sources([weak, strong], label="Dune: Part Two")
    assert ranked[0].url == "https://example.com/b"
    assert ranked[0].rank_score > ranked[1].rank_score


def test_rank_sources_keeps_relevant_reviews_ahead_of_viral_clips():
    review = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Dune: Part Two review",
                    "url": "https://example.com/review",
                    "content": "Critics say Dune: Part Two is stronger than the first film.",
                    "score": 0.84,
                    "published_date": "Fri, 16 Feb 2024 00:00:00 GMT",
                }
            ]
        },
        tag="review",
    )[0]
    clip = parse_oriane_video_results(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_viral",
                        "platform": "tiktok",
                        "platformId": "999",
                        "profileHandle": "fanedit",
                        "title": None,
                        "caption": "dune edit #dune",
                        "viewsCount": 2200000,
                        "likesCount": 462000,
                    }
                ]
            }
        },
        limit=1,
    )[0]
    ranked = rank_sources([clip, review], label="Dune: Part Two")
    assert ranked[0].provider == "tavily"
    assert ranked[0].url == "https://example.com/review"


def test_evidence_lines_keeps_text_and_video():
    review = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Critics review",
                    "url": "https://example.com/review",
                    "content": "Critics call the sequel a step up.",
                    "score": 0.8,
                }
            ]
        },
        tag="review",
    )
    clips = [
        parse_oriane_video_results(
            {
                "data": {
                    "results": [
                        {
                            "id": f"cnt_{idx}",
                            "platform": "tiktok",
                            "platformId": str(idx),
                            "profileHandle": "fan",
                            "caption": f"clip {idx}",
                            "viewsCount": 1_000_000 - idx,
                        }
                    ]
                }
            },
            limit=1,
        )[0]
        for idx in range(10)
    ]
    lines = evidence_lines(review + clips, per_kind=8)
    assert any("Critics call the sequel" in line for line in lines)
    assert sum("clip " in line for line in lines) == 8


def test_source_evidence_includes_transcript_and_comment():
    src = parse_oriane_video_results(
        {
            "data": {
                "results": [
                    {
                        "id": "cnt_ev",
                        "platform": "youtube",
                        "platformId": "abc",
                        "profileHandle": "reviewer",
                        "title": "Dune review",
                        "caption": "Short caption.",
                        "viewsCount": 1000,
                        "publishedAt": "2026-12-11T00:00:00.000Z",
                        "commentsGlobalSentimentPolarity": 0.5,
                        "commentsGlobalSentimentPolarityConfidence": 0.9,
                        "media": [{"transcript": "Pays off the first film."}],
                        "popularComments": [
                            {"content": "Better than part one.", "likesCount": 4}
                        ],
                    }
                ]
            }
        },
        limit=1,
    )[0]
    text = source_evidence(src)
    assert "Pays off the first film" in text
    assert "Better than part one" in text
    assert "1000" in text or "1,000" in text


def test_extract_presentation_uses_source_image_when_oriane_image_missing():
    sources = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Poster page",
                    "url": "https://example.com/poster",
                    "content": "Still from the film.",
                    "images": [{"url": "https://images.example.com/still.jpg"}],
                }
            ]
        },
        tag="g",
    )
    presentation = extract_presentation(
        label="Dune: Part Two",
        sources=sources,
        oriane_items=None,
        tavily_general={"images": [{"url": "https://images.example.com/hero.jpg"}]},
    )
    assert presentation.image_url in {
        "https://images.example.com/still.jpg",
        "https://images.example.com/hero.jpg",
    }
    assert presentation.pricing is None
    assert presentation.conditions is None


def test_build_combined_results_copies_source_metadata():
    sources = parse_tavily_results(
        {
            "results": [
                {
                    "title": "Review",
                    "url": "https://example.com/r",
                    "content": "Great sequel.",
                    "score": 0.7,
                    "favicon": "https://example.com/favicon.ico",
                    "published_date": "Fri, 16 Feb 2024 00:00:00 GMT",
                }
            ]
        },
        tag="g",
    )
    rows = build_combined_results(sources, None)
    assert rows[0].relevance_score == 0.7
    assert rows[0].favicon_url == "https://example.com/favicon.ico"
    assert rows[0].published_at == "Fri, 16 Feb 2024 00:00:00 GMT"
