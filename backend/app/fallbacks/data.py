from app.api.schemas import ContentItem, ReferenceLayout


def fixture_reference(topic: str, screen_id: str | None = None) -> ReferenceLayout:
    return ReferenceLayout(
        screen_id=screen_id or "default-review-summary",
        pattern="review_summary",
        title=f"Review summary for {topic}",
        columns=2,
        show_hero=True,
        accent_color="#5B5FEA",
        source="default",
    )


def fixture_items(topic: str, limit: int) -> list[ContentItem]:
    base = [
        ContentItem(
            id="fx-1",
            title=f"{topic.title()}: hidden gems this week",
            subtitle="Curated by Alex River",
            image_url="https://placehold.co/600x400/5B5FEA/white?text=Gem",
            tags=["curated", "weekly"],
            url="https://example.com/gems",
        ),
        ContentItem(
            id="fx-2",
            title="Jamie Vale on building in public",
            subtitle="Notes from the indie hallway",
            image_url="https://placehold.co/600x400/111827/white?text=Build",
            tags=["makers", "story"],
            url="https://example.com/build",
        ),
        ContentItem(
            id="fx-3",
            title="Thread: best onboarding flows",
            subtitle="Pulled via Oriane metadata",
            image_url="https://placehold.co/600x400/059669/white?text=Flow",
            tags=["ux", "onboarding"],
            url="https://example.com/onboarding",
        ),
    ]
    return base[: max(1, min(limit, len(base)))]
