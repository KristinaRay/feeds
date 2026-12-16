"""Compatibility views over a single ranked source collection."""

from app.api.schemas import (
    CombinedResultRow,
    ContentItem,
    ReviewSource,
    ReviewSummaryResponse,
)

DERIVED_FIELDS = {"video_results", "combined_results", "links"}


def build_combined_results(
    sources: list[ReviewSource],
    oriane_items: list[ContentItem] | None = None,
) -> list[CombinedResultRow]:
    """Keep the old function signature; metadata items aren't review sources."""
    return [
        CombinedResultRow.model_validate(
            source.model_dump() | {"detail": source.snippet, "tags": source.hashtags}
        )
        for source in sources
        if source.kind in {"text", "video"}
    ]


def restore_result(payload: dict) -> dict:
    return ReviewSummaryResponse.model_validate(payload).model_dump(mode="json")
