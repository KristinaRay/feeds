from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, Field, computed_field, model_validator


class Category(StrEnum):
    product = "product"
    event = "event"
    bank = "bank"
    hotel = "hotel"
    restaurant = "restaurant"
    app = "app"
    movie = "movie"
    book = "book"
    course = "course"
    destination = "destination"
    news = "news"


class InputMode(StrEnum):
    text = "text"
    image = "image"
    url = "url"


class FlowRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=6, ge=1, le=24)
    session_id: str | None = Field(default=None, max_length=128)
    user_id: str | None = Field(default=None, max_length=128)


class ReferenceLayout(BaseModel):
    screen_id: str
    pattern: str
    title: str
    columns: int = 2
    show_hero: bool = True
    accent_color: str = "#5B5FEA"
    source: str = "default"


class ContentItem(BaseModel):
    id: str
    title: str
    subtitle: str | None = None
    image_url: str | None = None
    tags: list[str] = Field(default_factory=list)
    url: str | None = None
    source: str = "oriane"


class PrototypePayload(BaseModel):
    topic: str
    layout: ReferenceLayout
    items: list[ContentItem]
    hero_title: str
    hero_subtitle: str


class FlowResponse(BaseModel):
    prototype: PrototypePayload
    reference: ReferenceLayout
    degraded: bool
    degraded_sources: list[str]
    latency_ms: float


class ReviewFlowRequest(BaseModel):
    category: Category | None = None
    input_mode: InputMode
    text: str | None = Field(default=None, max_length=500)
    text_hint: str | None = Field(default=None, max_length=300)
    image_base64: str | None = None
    url: str | None = Field(default=None, max_length=2000)
    question: str | None = Field(default=None, max_length=500)
    session_id: str | None = Field(default=None, max_length=128)
    user_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def check_input(self) -> "ReviewFlowRequest":
        if self.input_mode == InputMode.text and not (self.text and self.text.strip()):
            raise ValueError("text is required for text input_mode")
        if self.input_mode == InputMode.image and not self.image_base64:
            raise ValueError("image_base64 is required for image input_mode")
        if self.input_mode == InputMode.url and not (self.url and self.url.strip()):
            raise ValueError("url is required for url input_mode")
        return self


class ResolvedQuery(BaseModel):
    label: str
    general_query: str
    video_query: str
    image_query_inferred: bool = False
    vision_label: str | None = None


class ReviewSource(BaseModel):
    id: str
    kind: str
    title: str
    url: str | None = None
    snippet: str | None = None
    sentiment_score: float = 0.0
    provider: str = "tavily"
    thumbnail_url: str | None = None
    published_at: str | None = None
    relevance_score: float | None = None
    favicon_url: str | None = None
    image_url: str | None = None
    platform: str | None = None
    platform_type: str | None = None
    author_name: str | None = None
    author_handle: str | None = None
    author_avatar_url: str | None = None
    author_verified: bool | None = None
    author_followers: int | None = None
    views_count: int | None = None
    likes_count: int | None = None
    comments_count: int | None = None
    shares_count: int | None = None
    interactions_count: int | None = None
    duration_sec: float | None = None
    hashtags: list[str] = Field(default_factory=list)
    engagement_rate: float | None = None
    comment_sentiment: float | None = None
    transcript_excerpt: str | None = None
    popular_comments: list[str] = Field(default_factory=list)
    language: str | None = None
    rank_score: float = 0.0


class ReviewQuote(BaseModel):
    text: str
    source_title: str
    url: str | None = None


class EntityPresentation(BaseModel):
    image_url: str | None = None
    video_url: str | None = None
    video_urls: list[str] = Field(default_factory=list)
    pricing: str | None = None
    conditions: str | None = None


class PlaceInfo(BaseModel):
    query: str
    name: str | None = None
    address: str | None = None
    rating: float | None = None
    ratings_count: int | None = None
    maps_url: str | None = None
    static_map_url: str | None = None
    embed_url: str | None = None
    source: str = "google_maps"


class CombinedResultRow(BaseModel):
    provider: str
    kind: str
    title: str
    detail: str | None = None
    url: str | None = None
    tags: list[str] = Field(default_factory=list)
    sentiment_score: float | None = None
    thumbnail_url: str | None = None
    published_at: str | None = None
    relevance_score: float | None = None
    favicon_url: str | None = None
    image_url: str | None = None
    platform: str | None = None
    author_name: str | None = None
    author_handle: str | None = None
    author_verified: bool | None = None
    views_count: int | None = None
    likes_count: int | None = None
    comments_count: int | None = None
    duration_sec: float | None = None
    popular_comments: list[str] = Field(default_factory=list)
    rank_score: float = 0.0


class SocialReach(BaseModel):
    video_count: int = 0
    total_views: int | None = None
    average_views: float | None = None
    total_likes: int | None = None
    total_interactions: int | None = None
    average_engagement: float | None = None
    platforms: list[str] = Field(default_factory=list)


class ReviewSummary(BaseModel):
    overall_review: str
    headline: str
    overall_sentiment: str
    themes: list[str]
    pros: list[str]
    cons: list[str]
    top_positive: list[ReviewQuote] = Field(default_factory=list)
    top_negative: list[ReviewQuote] = Field(default_factory=list)
    text_source_count: int
    video_source_count: int
    ai_generated: bool = False


class CompactReviewResponse(BaseModel):
    run_id: str = Field(default_factory=lambda: uuid4().hex)
    history_saved: bool = False
    category: Category | None = None
    query_label: str
    image_query_inferred: bool
    vision_label: str | None = None
    question: str | None = None
    question_answer: str | None = None
    summary: ReviewSummary
    sources: list[ReviewSource]
    presentation: EntityPresentation
    place: PlaceInfo | None = None
    social_reach: SocialReach | None = None
    reference: ReferenceLayout
    metadata: dict | None = None
    degraded: bool
    degraded_sources: list[str]
    latency_ms: float
    langfuse_trace_id: str | None = None
    langfuse_trace_url: str | None = None


class ReviewSummaryResponse(CompactReviewResponse):
    """Legacy projections computed only when a caller requests the full response."""

    @computed_field
    def video_results(self) -> list[ReviewSource]:
        return [source for source in self.sources if source.kind == "video"]

    @computed_field
    def combined_results(self) -> list[CombinedResultRow]:
        from app.api.review_views import build_combined_results

        return build_combined_results(self.sources)

    @computed_field
    def links(self) -> list[ReviewSource]:
        return [source for source in self.sources if source.url]
