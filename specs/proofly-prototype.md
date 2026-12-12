---
feature: proofly-prototype
phase: converge
status: done
---

# Proofly — review intelligence from text or image

## Interview

**Q1.** Primary user input for the jury demo?
- [x] A. Text **or** image (mutually exclusive per request) — recommended — matches brief
- [ ] B. Text only
- [ ] C. Text and image required together
Answer: A

**Q2.** What entities can users summarize?
- [x] A. `product`, `event`, `bank`, `hotel` (enum) — recommended — demo story clarity
- [ ] B. Free-form tags only
Answer: A

**Q3.** Where do reviews come from?
- [x] A. Tavily web search (text pages + video URLs), with Oriane metadata enrichment — recommended — `.env` has Tavily configured
- [ ] B. Oriane only
Answer: A

**Q4.** Image-only input when no vision API is configured?
- [x] A. Require optional `text_hint` OR degrade with entity-scoped generic query + `image_query_inferred: true` — recommended — keeps asyncio pipeline alive
- [ ] B. Hard error
Answer: A

**Q5.** Summary generation in skeleton?
- [x] A. Tavily `answer` + extractive themes from snippets (no extra LLM) — recommended — token-efficient; Langfuse traces pipeline
- [ ] B. Full LLM rewrite
Answer: A

**Q6.** Tavily integration surface?
- [x] A. Tavily HTTP API primary; MCP URL in config for parity with Cursor MCP — recommended — backend runs outside MCP host
- [ ] B. MCP-only from FastAPI
Answer: A

_(Prior interview: Mobbin layout reference, fixture fallbacks, Prometheus/logs/Langfuse — still apply to prototype shell.)_

## Council vote

| Decision | SWE | AI | QA | DESIGN | Result |
|---|---|---|---|---|---|
| Q1 Text or image | A | N/A | A | A | ADOPT A — MULTIPLE |
| Q2 Entity enum | A | N/A | A | A | ADOPT A — MULTIPLE |
| Q3 Tavily + Oriane | A | A | A | A | ADOPT A — MULTIPLE |
| Q4 Image degrade path | A | A | A | A | ADOPT A — MULTIPLE |
| Q5 Extractive summary | A | A | A | A | ADOPT A — MULTIPLE |
| Q6 HTTP + MCP config | A | N/A | A | A | ADOPT A — MULTIPLE |

Cross-examination: pivot extends Proofly from feed cards to **review summary** while keeping Mobbin shell and Oriane substance. AI: max 2 Tavily calls/request (`text`, `video`-biased), monitor via Langfuse + latency histogram. Dissent: none.

## Summary

Proofly accepts **text or image** plus an **entity type** (product, event, bank, hotel), searches **text and video** review signals via **Tavily**, enriches with **Oriane** metadata, applies a **Mobbin** summary layout reference, and returns **aggregated feedback** (sentiment skew, themes, pros/cons, sources). FastAPI + asyncio + fallbacks; Streamlit shows the jury-facing summary; Prometheus, logs, and Langfuse unchanged.

## Problem

People check products, events, banks, and hotels across scattered text reviews and video takes. There is no single flow from a name or photo to trustworthy, source-typed feedback in a UI pattern worth demoing.

## Goals

- One flow: text **or** image → multi-source review search → summary feedback → Mobbin-styled prototype view
- Tavily-powered discovery across web text and video URLs
- Entity-aware query templates for product / event / bank / hotel
- Demo-safe fallbacks when Tavily, Mobbin, or Oriane fail

## Non-goals

- Verified purchase review ingestion or bank-regulatory compliance claims
- Full video transcription in v0 (link-level video sources only)
- Storing user images permanently
- Replacing human judgment for financial or medical decisions

## Requirements

- **R1.** `POST /api/v1/flows/reference-to-prototype` remains for feed demos (`topic`, optional `mobbin_screen_id`, `limit`).
- **R2.** `POST /api/v1/flows/review-summary` MUST accept `entity_type` ∈ {`product`,`event`,`bank`,`hotel`}, `input_mode` ∈ {`text`,`image`}, and mode-specific fields: `text` (text mode) or `image_base64` with optional `text_hint` (image mode).
- **R3.** The review pipeline MUST call Tavily (when `TAVILY_API_KEY` set) with entity-aware queries and classify hits as `text` or `video` by URL heuristic.
- **R4.** The response MUST include `summary` with `headline`, `overall_sentiment`, `themes`, `pros`, `cons`, `text_source_count`, `video_source_count`, and `sources[]` (`kind`, `title`, `url`, `snippet`).
- **R5.** When Tavily fails or is unconfigured, the system MUST return fixture review data, `degraded: true`, and list `tavily` in `degraded_sources`.
- **R6.** Oriane SHOULD enrich entity metadata when configured; on failure, omit enrichment without failing the whole request.
- **R7.** Mobbin reference for `review_summary` pattern SHOULD load when configured; else fixture layout.
- **R8.** `GET /health`, `GET /metrics`, structured logs, optional Langfuse traces (`tavily.search`, `oriane.enrich`, `assemble.summary`) — unchanged baselines.
- **R9.** Streamlit MUST support entity picker, text **or** image upload, and render summary + source lists.
- **R10.** Tests MUST cover text-mode and image-mode (with hint) fixture paths and Tavily result parsing (fake payloads only).

## User / system scenarios

- **S1.** Given text `"Grand Hyatt"` and `entity_type=hotel`, when the user runs review-summary, then Tavily hits include text and video URLs and the summary lists themes and source counts.
- **S2.** Given an uploaded bank card image without hint, when vision is unavailable, then `image_query_inferred` is true and fixture or generic-query results still return a summary.
- **S3.** Given Tavily down, when the user searches a product, then fixtures fill `summary` and `degraded` is true.

## Constraints

- Python 3.11+, FastAPI, Streamlit, httpx, prometheus-client, optional Langfuse
- Tavily: `TAVILY_API_KEY`, optional `TAVILY_MCP_URL` / `TAVILY_MCP_MODE` for MCP bridge documentation
- Max **2** Tavily HTTP calls per review request (general + video-biased)
- p95 &lt; 6s with live Tavily; &lt; 2s on fixtures
- `.env` at repo root; never commit secrets
- Fake names only in tests

## Acceptance

- `pytest backend/tests` passes
- `POST /api/v1/flows/review-summary` with `{"entity_type":"hotel","input_mode":"text","text":"Riverside Inn"}` returns `summary` + `sources`
- Streamlit: image or text path renders summary
- `/metrics` exposes Tavily fallback counters

## Assumptions

- Tavily REST (`https://api.tavily.com/search`) is used from the backend; MCP URL is the same vendor for Cursor-side tooling.
- Image understanding is hint-based until a vision provider is added.
- Mobbin/Oriane HTTP adapters remain as implemented.

## Open questions

- `TBD` (owner: team): wire Cursor Tavily MCP as optional sidecar — HTTP client is sufficient for jury

## Spec review

Added Tavily call budget (AI). Added `image_query_inferred` flag (QA). Added video URL heuristics (QA). Split legacy R1 from review flow R2–R10.

## Plan

### Approach

Add `review_orchestrator.py`: resolve query → parallel Tavily searches (async) + optional Oriane enrich + Mobbin `review_summary` layout → `ReviewSummaryResponse`. `clients/tavily.py` wraps REST. `pipeline/summarize.py` builds extractive summary from Tavily `answer` and snippets. Streamlit becomes dual-mode (reviews primary). Config loads `../.env` for monorepo runs.

### Mapping

| Spec | Design choice |
|---|---|
| R2 | `api/schemas.py`, `routes.py` |
| R3–R5 | `clients/tavily.py`, `fallbacks/reviews.py` |
| R4, R6–R7 | `pipeline/review_orchestrator.py`, `summarize.py` |
| R8 | existing observability |
| R9 | `frontend/streamlit_app.py` |
| R10 | `tests/test_review_pipeline.py`, `test_api.py` |

### Files and interfaces

- `backend/app/clients/tavily.py` — async search
- `backend/app/pipeline/query_resolver.py` — text/image → search string
- `backend/app/pipeline/summarize.py` — themes/pros/cons
- `backend/app/pipeline/review_orchestrator.py`
- `backend/app/fallbacks/reviews.py`
- Update `config.py`, `schemas.py`, `routes.py`, `metrics.py`, `streamlit_app.py`, `.env.example`, `README.md`

### Data and migrations

None. Ephemeral; images processed in-memory only.

### Test strategy

- Unit: URL classify, summarize fake Tavily JSON, query resolver
- API: review-summary fixture mode
- Manual: Streamlit text + image jury path

### Risks

| Risk | Detection | Mitigation |
|---|---|---|
| Tavily rate limits | 429 metrics | Backoff + fixture |
| Image query too vague | low source count | `text_hint` + inferred flag |
| Secret leakage | git scan | `.gitignore` `.env` |

## Tasks

| Spec | Tasks |
|---|---|
| R2–R5, R8 | T005 |
| R4, R6–R7 | T005 |
| R9 | T006 |
| R10 | T007 |
| Docs | T008 |

- [x] **T001–T004** _(prior feed prototype skeleton)_
- [x] **T005** Tavily client, review orchestrator, API route, config/metrics
- [x] **T006** Streamlit text/image + entity UI
- [x] **T007** Review tests (12 pytest total)
- [x] **T008** README + `.env.example` Tavily vars

## Converge

### Traceability

| Spec | Proof | Result |
|---|---|---|
| R2–R5 | `test_review_summary_fixture_mode`, `test_review_flow_fixture_mode` | pass |
| R9 | `frontend/streamlit_app.py` | pass |
| R10 | `test_review_pipeline.py` | pass |

### Verdict

`done` — spec matches review-summary flow with Tavily, text/image input, entity types product/event/bank/hotel.

**Spec review (amendment pass):** none beyond Tavily MCP sidecar TBD.