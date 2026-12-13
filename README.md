# Proofly

**Proofly** turns **text, image, or link** input into **review intelligence** for **products, events, banks, hotels, restaurants, apps, movies, books, courses, destinations, and news / facts**. It recognizes uploaded images with **Nebius** vision models, classifies each search automatically, searches **text and video** signals with **Tavily**, collects **Instagram, TikTok, and YouTube** videos through **Oriane**, answers a **specific user question** with a Nebius research model, and renders the result in **Streamlit**. The backend is **FastAPI** + **asyncio**, with **Prometheus**, structured logs, upstream fallbacks, and optional **Langfuse** tracing.

## Why people would use it

Before booking, buying, or attending, people skim scattered reviews and video takes. Proofly aggregates cross-format feedback in one request—from a hotel name, a pasted page, or a photo of a bank card (with an optional hint).

## How a search runs

1. **Resolve the query.** Text is used as entered. A URL becomes a label from the page slug. An image is identified by the Nebius vision model when `NEBIUS_API_KEY` is set; otherwise the optional hint is used.
2. **Classify the search.** Nebius labels the query automatically. A query that fits several categories, such as a short shared name, stays unlabeled and is searched as entered. News searches use Tavily’s news topic.
3. **Fetch in parallel.** Tavily runs a general search and a video-biased search. Oriane adds content metadata and social videos. Place categories (hotel, restaurant, destination, bank, event) also look up Google Places.
4. **Rank and summarize.** Sources are ordered by relevance, views, engagement, recency, and whether the title or caption mentions the searched name. Nebius writes the overall review and, when asked, a grounded answer. If that model is unavailable, the summary stays extractive and the question is answered from the closest matching snippet.

## Architecture

```mermaid
flowchart LR
  ST[Streamlit] --> API[POST /flows/review-summary]
  API --> V[Nebius vision]
  API --> C[Nebius category]
  V --> Q[Resolve query]
  C --> Q
  Q --> TV[Tavily text + video]
  Q --> OV[Oriane metadata + social video]
  Q --> GM[Google Places]
  TV --> R[Rank sources]
  OV --> R
  R --> S[Nebius summary + Q&A]
  GM --> S
  S --> ST
```

Tavily HTTP is used from the backend; `TAVILY_MCP_URL` matches the Cursor MCP endpoint for the same vendor. When Tavily is unset or both searches fail, the review flow returns an empty source list and marks the result degraded. The legacy feed flow still uses fixtures when Oriane is unavailable.

## Quick start

Requires Python 3.11 or newer.

```bash
cd /Users/kristina/feeds
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # add Tavily, Nebius, Oriane, Langfuse and Google Maps keys for live results

# Terminal 1 — API
cd backend && uvicorn app.main:app --reload --port 8000

# Terminal 2 — UI
streamlit run frontend/streamlit_app.py
```

- Health: `http://127.0.0.1:8000/health`
- Metrics: `http://127.0.0.1:8000/metrics`
- Review flow: `POST /api/v1/flows/review-summary` with `{"input_mode":"text","text":"Harbor Inn","question":"Is it good for kids?"}`. The query is labeled automatically, and a search that fits several categories runs on the query itself.
- URL flow: same endpoint with `{"input_mode":"url","url":"https://www.yelp.com/biz/blue-finch-bistro-portland"}`
- Image flow: `{"input_mode":"image","image_base64":"…","text_hint":"optional"}` — Nebius vision identifies the entity when `NEBIUS_API_KEY` is set
- Legacy feed flow: `POST /api/v1/flows/reference-to-prototype`

## Streamlit

Search lives in the left sidebar: text, image, or URL, plus an optional question. The home canvas offers three sample searches. Recent searches are stored locally (up to 15) and can be restored.

Results use a trust-first layout:

- A trust banner names unavailable sources, or confirms that live sources were used
- A hero band with the query label, the inferred category when one fits, sentiment, and text/video counts
- An AI summary (“What reviewers say”) or an extractive overview, with highlights, concerns, and themes
- The user’s question and answer, when both are present
- Pricing, conditions, and top positive or negative quotes when the sources support them
- A filterable source grid (provider and type) showing creator, platform, date, engagement, duration, and a useful comment when present
- An aside with provider counts, social reach, and a map for place results

## Response fields

`POST /api/v1/flows/review-summary` returns `query_label`, the inferred `category` (empty when several categories fit), `summary`, `sources`, `video_results`, `combined_results`, `presentation`, optional `place`, optional `social_reach`, optional `question_answer`, `degraded`, `degraded_sources`, and `latency_ms`.

Each source can include published date, relevance, favicon, image, platform, creator, verification, views, likes, comments, duration, hashtags, engagement, comment sentiment, a short transcript excerpt, and up to two popular comments.

## Configuration

| Variable | Purpose |
|---|---|
| `ORIANE_API_BASE_URL`, `ORIANE_API_KEY` | Content metadata and social video search |
| `ORIANE_MAX_VIDEO_RESULTS`, `ORIANE_VIDEO_PROJECTION` | Video result cap (default 20) and projection (default `full`; retries `basic` if that call fails) |
| `TAVILY_API_KEY`, `TAVILY_MCP_URL`, `TAVILY_MCP_MODE` | Review web/video search (HTTP from backend) |
| `TAVILY_MAX_GENERAL_RESULTS`, `TAVILY_MAX_VIDEO_RESULTS` | Search caps (defaults 10 and 20) |
| `NEBIUS_API_KEY`, `NEBIUS_BASE_URL`, `NEBIUS_VISION_MODEL`, `NEBIUS_RESEARCH_MODEL` | Image recognition, category labeling, review rollup, and grounded question answering. Research calls fall back to the vision model when `NEBIUS_RESEARCH_MODEL` is empty |
| `GOOGLE_MAPS_API_KEY` | Places lookup, static map, and embed for place categories; a plain Maps link is returned without a key |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `LANGFUSE_PROJECT` | Optional pipeline tracing; the project name tags traces and is checked at startup |
| `PROOFLY_API_URL` | Streamlit → backend base URL (default `http://127.0.0.1:8000`) |

## Tests

```bash
pytest
```

From the backend directory:

```bash
cd backend && pytest
```

Tests isolate upstream keys and do not call live APIs. `make check` runs ruff, mypy, and pytest.

## Pre-commit

```bash
pip install -e ".[dev]"
pre-commit install   # or: make pre-commit
pre-commit run --all-files
```

Hooks run **ruff**, **mypy** (backend + Streamlit), and **pytest** before each commit.
