# Proofly

**Proofly** turns **text, image, or link** input into **review intelligence** for **products, events, banks, hotels, restaurants, apps, movies, books, courses, and destinations**. It recognizes uploaded images via **Nebius** vision models, searches **text and video** signals via **Tavily**, answers a **specific user question** via a Nebius research model, enriches with **Oriane**, applies a **Mobbin** summary layout reference, and renders jury-ready feedback in **Streamlit**. **FastAPI** + **asyncio**, **Prometheus**, structured logs, **fallbacks**, optional **Langfuse**.

## Why people would use it

Before booking, buying, or attending, people skim scattered reviews and YouTube takes. Proofly aggregates cross-format feedback in one request—from a hotel name or a photo of a bank card (with optional hint).

## Architecture

```mermaid
flowchart LR
  ST[Streamlit] --> API[POST /flows/review-summary]
  API --> Q[Resolve text/image query]
  Q --> TV[Tavily text + video search]
  API --> O[Oriane enrich]
  API --> M[Mobbin layout]
  TV --> S[Summary + sources]
  O --> S
  M --> S
  S --> ST
```

Tavily HTTP is used from the backend; `TAVILY_MCP_URL` matches the Cursor MCP endpoint for the same vendor. Without keys, fixtures keep demos running.

## Quick start (judges)

```bash
cd /Users/kristina/feeds
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # optional: add Mobbin/Oriane/Langfuse keys

# Terminal 1 — API
cd backend && uvicorn app.main:app --reload --port 8000

# Terminal 2 — UI
streamlit run frontend/streamlit_app.py
```

- Health: `http://127.0.0.1:8000/health`
- Metrics: `http://127.0.0.1:8000/metrics`
- Review flow: `POST /api/v1/flows/review-summary` with `{"category":"hotel","input_mode":"text","text":"Harbor Inn","question":"Is it good for kids?"}`
- URL flow: same endpoint with `{"category":"restaurant","input_mode":"url","url":"https://www.yelp.com/biz/blue-finch-bistro-portland"}`
- Image flow: `{"category":"bank","input_mode":"image","image_base64":"…","text_hint":"optional"}` — Nebius vision identifies the entity when `NEBIUS_API_KEY` is set
- Legacy feed flow: `POST /api/v1/flows/reference-to-prototype`

## Configuration

| Variable | Purpose |
|---|---|
| `MOBBIN_API_*` | UI reference |
| `ORIANE_API_*` | Metadata enrichment |
| `TAVILY_API_KEY`, `TAVILY_MCP_URL` | Review web/video search (HTTP from backend) |
| `NEBIUS_API_KEY`, `NEBIUS_BASE_URL`, `NEBIUS_VISION_MODEL`, `NEBIUS_RESEARCH_MODEL` | Image recognition + grounded question answering (OpenAI-compatible) |
| `GOOGLE_MAPS_API_KEY` | Places lookup + embed for place categories; plain Maps link without a key |
| `LANGFUSE_*`, `LANGFUSE_PROJECT` | Optional pipeline tracing; project name tags traces + startup auth check |
| `PROOFLY_API_URL` | Streamlit → backend base URL |

## Tests

```bash
cd backend && pip install -e ".[dev]" && pytest
```

## MCP note

Mobbin and Oriane MCP servers were not available in the scaffold environment. The HTTP clients in `backend/app/clients/` are the integration boundary—point them at your MCP gateway or official APIs when credentials are issued.

## Spec

Council spec: [`specs/proofly-prototype.md`](specs/proofly-prototype.md)