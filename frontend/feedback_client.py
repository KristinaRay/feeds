"""Feedback is final only once the backend confirms recording it."""

import httpx


def send_feedback(api_url: str, trace_id: str, useful: bool) -> bool:
    try:
        response = httpx.post(
            f"{api_url.rstrip('/')}/api/v1/feedback",
            json={"trace_id": trace_id, "useful": useful},
            timeout=10.0,
        )
        body = response.json() if response.is_success else None
    except (httpx.HTTPError, ValueError):
        return False
    return isinstance(body, dict) and body.get("recorded") is True
