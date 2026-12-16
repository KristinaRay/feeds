import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

from app.api.schemas import Category, PlaceInfo
from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import finish_observation, observation

logger = logging.getLogger(__name__)

PLACE_CATEGORIES = frozenset(
    {
        Category.hotel,
        Category.restaurant,
        Category.destination,
        Category.bank,
        Category.event,
    }
)

_SEARCH_URL = "https://www.google.com/maps/search/?api=1&query={query}"
_EMBED_URL = "https://www.google.com/maps/embed/v1/place?key={key}&q={q}"
_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.rating,"
    "places.userRatingCount,places.googleMapsUri"
)


def maps_search_url(query: str) -> str:
    return _SEARCH_URL.format(query=quote(query))


def maps_static_preview_url(
    api_key: str,
    query: str,
    *,
    width: int = 800,
    height: int = 400,
) -> str:
    """Static map image — no iframe, avoids Google Maps guest-review / translation chrome."""
    marker = quote(query)
    return (
        f"https://maps.googleapis.com/maps/api/staticmap?size={width}x{height}"
        f"&scale=2&markers=color:0x5B5FEA|{marker}&key={api_key}"
    )


def place_link_fallback(query: str) -> PlaceInfo:
    """Search link only — no key-free iframe (those show grey legal / review disclaimers)."""
    return PlaceInfo(
        query=query,
        maps_url=maps_search_url(query),
    )


def _embed_url(api_key: str, *, place_id: str | None, query: str) -> str:
    q = f"place_id:{place_id}" if place_id else query
    return _EMBED_URL.format(key=api_key, q=quote(q, safe=":"))


def parse_place(data: dict[str, Any], *, query: str, api_key: str | None) -> PlaceInfo | None:
    places = data.get("places") or []
    if not places or not isinstance(places[0], dict):
        return None
    p = places[0]
    display = p.get("displayName") or {}
    name = display.get("text") if isinstance(display, dict) else None
    place_id = p.get("id") or None
    label = name or query
    return PlaceInfo(
        query=query,
        name=name or None,
        address=p.get("formattedAddress") or None,
        rating=p.get("rating"),
        ratings_count=p.get("userRatingCount"),
        maps_url=p.get("googleMapsUri") or maps_search_url(query),
        static_map_url=maps_static_preview_url(api_key, label) if api_key else None,
        embed_url=_embed_url(api_key, place_id=place_id, query=label) if api_key else None,
    )


async def fetch_place(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    query: str,
) -> PlaceInfo:
    """Google Places (New) text search → first match. Raises when unconfigured."""
    api_key = settings.google_maps_api_key
    if not api_key:
        raise RuntimeError("google_maps_unconfigured")

    url = f"{settings.google_places_base_url.rstrip('/')}/places:searchText"
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": _FIELD_MASK,
        "Content-Type": "application/json",
    }
    try:
        with observation(
            settings,
            "gmaps.fetch_place",
            as_type="tool",
            input={"query": query},
        ) as obs:
            started = time.perf_counter()
            try:
                resp = await client.post(
                    url,
                    json={"textQuery": query, "pageSize": 1},
                    headers=headers,
                    timeout=settings.request_timeout_sec,
                )
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("places", []), list):
                    raise ValueError("gmaps_places_payload")
            except Exception:
                finish_observation(obs, started=started)
                raise
            place = parse_place(payload, query=query, api_key=api_key)
            if place is None:
                place = place_link_fallback(query)
                place = place.model_copy(
                    update={
                        "static_map_url": maps_static_preview_url(api_key, query),
                        "embed_url": _embed_url(api_key, place_id=None, query=query),
                    }
                )
            finish_observation(
                obs,
                started=started,
                output={
                    "name": place.name,
                    "rating": place.rating,
                    "fallback_only": place.name is None,
                },
            )
            return place
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="gmaps").inc()
        logger.warning(
            "gmaps_fetch_failed",
            extra={"extra_fields": {"error": str(exc), "query": query[:120]}},
        )
        raise
