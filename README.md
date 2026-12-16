# Proofly

**Proofly** turns **text, image, or link** input into **review intelligence** for **products, events, banks, hotels, restaurants, apps, movies, books, courses, destinations, and news / facts**. It recognizes uploaded images with **Nebius** vision models, classifies each search automatically, searches **text and video** signals with **Tavily**, collects **Instagram, TikTok, and YouTube** videos through **Oriane**, answers a **specific user question** with a Nebius research model, and renders the result in **Streamlit**. The backend is **FastAPI** + **asyncio**, with **Prometheus**, structured logs, upstream fallbacks, and optional **Langfuse** tracing.

## Why people would use it

Before booking, buying, or attending, people skim scattered reviews and video takes. Proofly aggregates cross-format feedback in one request—from a hotel name, a pasted page, or a photo of a bank card (with an optional hint).

<video src="assets/proofly-showcase.mp4" width="960" controls></video>

## How a search runs

1. **Resolve the query.** Text is used as entered. A URL becomes a label from the page slug. An image is identified by the Nebius vision model when `NEBIUS_API_KEY` is set; otherwise the optional hint is used.
2. **Classify the search.** Nebius labels the query automatically. A query that fits several categories, such as a short shared name, stays unlabeled and is searched as entered. News searches use Tavily’s news topic.
3. **Fetch in parallel.** Tavily runs a general search and a video-biased search. Oriane adds content metadata and social videos. Place categories (hotel, restaurant, destination, bank, event) also look up Google Places.
4. **Rank and summarize.** Ranking uses relevance, engagement, recency and name matches. Dates without a timezone are treated as UTC. Nebius generates the summary and optional answer in parallel, skipping both when there is no evidence. If generation fails, Proofly uses an extractive summary and answers only when a passage matches the question. Otherwise `question_answer` is null.

### Local review analysis

VADER scores review snippets and video text locally. Video scores also use Oriane's comment polarity when available, otherwise the mean score of sampled comments. New `sentiment_score` values range from −1 to +1; scores ≥ 0.05 are positive and ≤ −0.05 negative. Quotes are scored on the displayed excerpt itself.

Without a model summary, each source gets one vote. Ties and no directional votes are `mixed`; no evidence is `neutral`. YAKE extracts up to five keyword phrases from the review text, not engagement metadata. Keywords are not treated as pros or cons. Both tools are configured for English and require no additional API keys or model downloads.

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

The backend calls Tavily over HTTP. If a provider fails, successful branches still contribute sources. `degraded_sources` identifies fallbacks, including a single failed Tavily search or a retry with Oriane's basic projection. Only the legacy feed substitutes fixture content.

Langfuse initializes in the background and batches trace exports until shutdown. Cold requests can run without tracing. Offline experiments recompute the current rubric for each case and compare actual scores with independent expectations.

## Docker Compose

Requires Docker. API keys stay in `.env` and are not copied into images.

```bash
cp .env.example .env
VERSION_TAG=$(git rev-parse --short=12 HEAD) docker compose up --build
```

Omit `VERSION_TAG=...` to bake `unknown`, or set it in `.env`. The value is passed as a build arg and becomes `ENV VERSION_TAG` in the image (used for offline rubric metadata). A `VERSION_TAG` in `.env` still overrides at runtime via `env_file`.

- UI: `http://127.0.0.1:8501`
- API: `http://127.0.0.1:8000`
- Prometheus: `http://127.0.0.1:9090`
- Grafana: `http://127.0.0.1:3000` (default `admin` / `admin`)

Compose starts PostgreSQL and sets `DATABASE_URL` for the API. The API applies versioned migrations on connection. If the database is unavailable, `/health` reports `"database": "unavailable"` while `"status"` stays `ok`. Later health checks and history operations retry with backoff from 1 to 30 seconds. Without `DATABASE_URL`, history is disabled and history endpoints return 503.

Streamlit keeps up to 15 unconfirmed saves in a local JSON file, backed by the `proofly_history` volume in Compose. It merges these with remote history by `run_id`, so a delayed database commit does not create a duplicate. Local entries are not automatically uploaded.

Responses include `X-Request-ID`. Grafana loads the **Proofly API** dashboard from Prometheus.

## Quick start

Requires Python 3.11 or newer.

```bash
python3 -m venv .venv && source .venv/bin/activate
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

Search lives in the left sidebar: Text, Photo, or Link, plus an optional question. The home canvas offers three sample searches. The sidebar fetches recent search metadata once per rerun and loads results on demand. Feedback is confirmed only when the API returns `recorded: true`.

Results use a trust-first layout:

- A trust banner names unavailable sources, or confirms that live sources were used
- A hero band with the query label, the inferred category when one fits, sentiment, and text/video counts
- An AI summary (“What reviewers say”) or an extractive overview, with highlights, concerns, and themes
- The user’s question and answer, when both are present
- Pricing, conditions, and top positive or negative quotes when the sources support them
- A filterable source grid (provider and type) showing creator, platform, date, engagement, duration, and a useful comment when present
- An aside with provider counts, social reach, and a map for place results

## Response fields

`POST /api/v1/flows/review-summary` returns `query_label`, the inferred `category` (empty when several categories fit), `summary`, `sources`, `video_results`, `combined_results`, `presentation`, optional `place`, optional `social_reach`, optional `question_answer`, `degraded`, `degraded_sources`, `latency_ms`, and optional `langfuse_trace_id` / `langfuse_trace_url`.

Each source can include published date, relevance, favicon, image, platform, creator, verification, views, likes, comments, duration, hashtags, engagement, comment sentiment, a short transcript excerpt, and up to two popular comments.

New responses have a stable `run_id` and a `history_saved` flag. The API waits at most two seconds for persistence within the review deadline. A late or failed save returns the completed review with `history_saved: false`. A review that exceeds the deadline before completion returns HTTP 504.

- `POST /api/v1/flows/review-summary?compact=true` returns canonical `sources` without the derived `video_results`, `combined_results` and `links` arrays.
- `GET /api/v1/history/?include_result=false` lists metadata only, newest first (default 15, maximum 50).
- `GET /api/v1/history/{run_id}?compact=true` restores one compact result. Omit these flags for the original full responses.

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
| `LANGFUSE_PROJECT_ID` | Optional Langfuse project id. When set, review responses include a trace URL |
| `LANGFUSE_ENVIRONMENT`, `LANGFUSE_RELEASE` | Trace environment (default `development`) and release (default `0.1.0`) |
| `LANGFUSE_PROMPT_SYNC` | Upload the code prompts to Langfuse on API startup (default `true`). Set `false` on extra replicas |
| `NEBIUS_INPUT_USD_PER_MILLION`, `NEBIUS_OUTPUT_USD_PER_MILLION` | Optional token prices. Cost is sent only when both are set |
| `VERSION_TAG` | Optional version for offline rubric dataset runs. Compose/Docker bake it via build arg (`unknown` if unset); local runs fall back to `git rev-parse` |
| `PROOFLY_API_URL` | Streamlit → backend base URL (default `http://127.0.0.1:8000`) |
| `REVIEW_TIMEOUT_SEC` | Review deadline (default 50, maximum 55 seconds; Streamlit waits 60 seconds) |
| `PROOFLY_HISTORY_PATH` | UI fallback file in an existing writable directory (default `frontend/.search_history.json`) |
| `DATABASE_URL` | Optional search-history database. Compose uses PostgreSQL. Unset keeps local JSON history |

## Tests

From the project root, with Python 3.11+ and a virtual environment:

```bash
make install       # install runtime and dev dependencies, including YAKE and VADER
make check         # Ruff, mypy and pytest, including Streamlit
make check-backend # the same checks from backend/
```

The Make targets prefer `.venv`. For a backend-only environment, run `python -m pip install -e ".[dev]"` inside `backend/`, then `python -m ruff check .`, `python -m mypy` and `python -m pytest`. Streamlit integration tests skip when Streamlit is absent. Tests isolate upstream keys and do not call live APIs.

## Pre-commit

```bash
pip install -e ".[dev]"
pre-commit install   # or: make pre-commit
pre-commit run --all-files
```

Hooks run **ruff**, **mypy** (backend + Streamlit), and **pytest** before each commit.
