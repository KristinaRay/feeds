from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_metrics():
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "proofly_requests_total" in r.text


def test_review_summary_fixture_mode():
    r = client.post(
        "/api/v1/flows/review-summary",
        json={
            "category": "hotel",
            "input_mode": "text",
            "text": "Harbor Quay Inn",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["summary"]["headline"]
    assert body["category"] == "hotel"
    assert body["degraded"] is True
    assert body["summary"]["overall_review"]
    assert body["presentation"]["pricing"]
    assert len(body["links"]) >= 1
    assert body["place"]["maps_url"]
    assert body["place"]["maps_url"]


def test_review_summary_url_mode():
    r = client.post(
        "/api/v1/flows/review-summary",
        json={
            "category": "restaurant",
            "input_mode": "url",
            "url": "https://www.yelp.com/biz/blue-finch-bistro-portland",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["category"] == "restaurant"
    assert "blue finch bistro" in body["query_label"].lower()


def test_review_summary_with_question():
    r = client.post(
        "/api/v1/flows/review-summary",
        json={
            "category": "hotel",
            "input_mode": "text",
            "text": "Harbor Quay Inn",
            "question": "Is it good for kids?",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["question"] == "Is it good for kids?"


def test_review_summary_requires_url():
    r = client.post(
        "/api/v1/flows/review-summary",
        json={"category": "hotel", "input_mode": "url"},
    )
    assert r.status_code == 422


def test_reference_to_prototype_fixture_mode():
    r = client.post(
        "/api/v1/flows/reference-to-prototype",
        json={"topic": "design tools", "limit": 2},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["degraded"] is True
    assert "prototype" in body
    assert len(body["prototype"]["items"]) >= 1