from app.api.schemas import (
    Category,
    EntityPresentation,
    ReviewQuote,
    ReviewSource,
    ReviewSummary,
)


def fixture_summary(label: str, category: Category) -> ReviewSummary:
    return ReviewSummary(
        overall_review=(
            f"Sample overall feedback for {label}: mixed but usable {category.value}."
        ),
        headline=f"Sample {category.value} feedback for {label}",
        overall_sentiment="mixed",
        themes=["service", "value", "quality"],
        pros=["Consistent praise for core experience"],
        cons=["Occasional complaints about wait times"],
        top_positive=[
            ReviewQuote(
                text="Friendly staff and smooth check-in.",
                source_title=f"{label} — detailed write-up",
                url="https://example.com/review-text",
            ),
        ],
        top_negative=[
            ReviewQuote(
                text="Mixed opinions on pricing versus amenities.",
                source_title=f"{label} — forum thread",
                url="https://example.com/review-forum",
            ),
        ],
        text_source_count=2,
        video_source_count=1,
    )


def fixture_sources(label: str) -> list[ReviewSource]:
    return [
        ReviewSource(
            id="fx-t1",
            kind="text",
            title=f"{label} — detailed write-up",
            url="https://example.com/review-text",
            snippet="Guests mention friendly staff and a smooth check-in.",
            sentiment_score=2.0,
        ),
        ReviewSource(
            id="fx-t2",
            kind="text",
            title=f"{label} — forum thread",
            url="https://example.com/review-forum",
            snippet="Mixed opinions on pricing versus amenities.",
            sentiment_score=-1.0,
        ),
        ReviewSource(
            id="fx-v1",
            kind="video",
            title=f"{label} — video recap",
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            snippet="Video overview highlighting strengths and drawbacks.",
            sentiment_score=0.0,
        ),
    ]


def fixture_presentation(label: str) -> EntityPresentation:
    return EntityPresentation(
        image_url=f"https://placehold.co/800x450/5B5FEA/white?text={label.replace(' ', '+')}",
        video_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        pricing="From $129 / night",
        conditions="Free cancellation up to 48h; resort fee may apply.",
    )