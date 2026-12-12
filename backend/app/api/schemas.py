from enum import StrEnum

from pydantic import BaseModel, Field, model_validator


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


class InputMode(StrEnum):
    text = "text"
    image = "image"
    url = "url"


class FlowRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    mobbin_screen_id: str | None = None
    limit: int = Field(default=6, ge=1, le=24)


class ReferenceLayout(BaseModel):
    screen_id: str
    pattern: str
    title: str
    columns: int = 2
    show_hero: bool = True
    accent_color: str = "#5B5FEA"
    source: str = "mobbin"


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
    category: Category
    input_mode: InputMode
    text: str | None = Field(default=None, max_length=500)
    text_hint: str | None = Field(default=None, max_length=300)
    image_base64: str | None = None
    url: str | None = Field(default=None, max_length=2000)
    question: str | None = Field(default=None, max_length=500)
    mobbin_screen_id: str | None = None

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


class ReviewSummaryResponse(BaseModel):
    category: Category
    query_label: str
    image_query_inferred: bool
    vision_label: str | None = None
    question: str | None = None
    question_answer: str | None = None
    summary: ReviewSummary
    sources: list[ReviewSource]
    video_results: list[ReviewSource] = Field(default_factory=list)
    combined_results: list[CombinedResultRow] = Field(default_factory=list)
    links: list[ReviewSource]
    presentation: EntityPresentation
    place: PlaceInfo | None = None
    reference: ReferenceLayout
    metadata: dict | None = None
    degraded: bool
    degraded_sources: list[str]
    latency_ms: float