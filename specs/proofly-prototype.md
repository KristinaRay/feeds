---
feature: proofly-prototype
phase: converge
status: done
amendment: ux-ui-design-refresh
---

# Proofly — review intelligence from text, image, or link

## Interview

**Q1.** Primary user input?
- [x] A. Text, image, or URL (one per request) — recommended — matches shipped product
- [ ] B. Text only
Answer: A

**Q2.** Entity coverage?
- [x] A. Ten `category` values (product … destination) — recommended
- [ ] B. Original four-type enum only
Answer: A

**Q3.** Review signals?
- [x] A. Tavily (text + video URLs) + Oriane social/video + optional Nebius synthesis — recommended
- [ ] B. Tavily only
Answer: A

**Q4.** UX north star for this amendment?
- [x] A. **Trust-first review hub** — score + AI rollup + filterable source grid (Nike / Klook / Fresha patterns) — recommended — DESIGN
- [ ] B. Keep current Streamlit dump layout, polish colors only
- [ ] C. Marketing landing page + separate results app
Answer: A

**Q5.** Where should search live?
- [x] A. Persistent left sidebar + results canvas (current skeleton, refined) — recommended
- [ ] B. Top search bar only (Google-style)
- [ ] C. Wizard steps (input → loading → results)
Answer: A

**Q6.** Degraded / fixture mode visibility?
- [x] A. Inline **trust banner** + per-source badges (not log-only) — recommended — QA + DESIGN
- [ ] B. Hide degradation from users
Answer: A

_(Prior interview: fallbacks, Langfuse, MCP vs HTTP — still apply.)_

## Council vote (UX amendment)

| Decision | SWE | AI | QA | DESIGN | Result |
|---|---|---|---|---|---|
| Q4 Trust-first hub | A | A | A | A | ADOPT A — MULTIPLE |
| Q5 Sidebar + canvas | A | N/A | A | A | ADOPT A — MULTIPLE |
| Q6 Trust banner | A | A | A | A | ADOPT A — MULTIPLE |

**DESIGN dissent (recorded, not adopted):** C — a separate marketing site duplicates Streamlit; defer.

**Cross-examination:** DESIGN leads this pass. SWE confirms no new API fields required for v1 UI; optional `star_histogram` later. AI: keep Nebius rollup visually distinct from extractive (Nike “What reviewers say” pattern). QA: empty, loading, degraded, and filter-zero states must be specified.

## Summary

Proofly accepts **text, image, or URL** plus **category**, aggregates **Tavily + Oriane** (and **Nebius** when configured), and renders a review summary in Streamlit. This amendment specifies a **senior UX/UI refresh**: clearer hierarchy, trust signals, and scannable sources—without changing the FastAPI contract.

## Problem (UX)

The results view grew feature-complete but **reads as a long vertical report**: metrics, summary, Q&A, maps, quotes, and combined cards compete for attention; degradation is invisible unless you know logs; empty and loading states do not match the quality of the suggestion cards on the home canvas.

## Goals (UX)

- **Glanceable verdict** — sentiment, source counts, and AI vs extractive summary in one hero band (Nike / Klaviyo reference).
- **Trust & transparency** — degraded/fixture banner, provider badges, “how this was built” microcopy.
- **Scannable evidence** — Klook-style filter chips + Fresha-style sidebar stats on wide layout; card grid unchanged underneath.
- **Focused Q&A** — user question in a dedicated callout, not buried below the fold.
- **Layout accent** — use `reference.pattern` / accent from API to tint hero border and primary CTA where present.

## Non-goals (UX amendment)

- Full custom React front end (stay on Streamlit for this slice)
- Star histogram or verified-buyer badges (needs new backend aggregates)
- Dark mode theming (optional later)
- Replacing sidebar search with global command palette

## Requirements (baseline — shipped)

- **R1.** `POST /api/v1/flows/reference-to-prototype` — legacy feed demo.
- **R2.** `POST /api/v1/flows/review-summary` — `category`, `input_mode` ∈ {`text`,`image`,`url`}, mode fields, optional `question`, optional `session_id` / `user_id`.
- **R3.** Tavily when configured; URL heuristic for `text` vs `video` sources.
- **R4.** `summary` + `sources` + `combined_results` + optional `place`, `presentation`, `question_answer`.
- **R5.** Fixtures + `degraded` + `degraded_sources` on upstream failure.
- **R6–R8.** Oriane, observability (Prometheus, logs, Langfuse).
- **R9.** Streamlit: category, text/image/url, results.
- **R10.** Tests: fake names only.

## Requirements (UX amendment — new)

- **R11.** **Design tokens** — centralize in one Streamlit CSS block: `--proofly-accent` (from `reference.accent_color` or `#5B5FEA`), neutrals `#0f172a` / `#64748b` / `#e2e8f0`, sentiment colors (reuse `SENTIMENT_COLORS`), 8px spacing scale, `border-radius: 12px` cards.
- **R12.** **Hero band** — top of results: entity title (`query_label`), category chip, sentiment pill, 4 stat tiles (text/video/latency/AI vs extractive); max width 1200px centered.
- **R13.** **AI summary module** — when `summary.ai_generated`: soft gradient panel + sparkle label “What reviewers say” + body copy (Nike pattern). When false: muted panel titled “Overview from sources” with Tavily/extractive caption (no fake AI chrome).
- **R14.** **Trust banner** — when `degraded`: full-width `st.warning` with human copy listing `degraded_sources` and “Some data may be sample or incomplete.” When not degraded: optional slim success “Live sources connected.”
- **R15.** **Layout (wide)** — two columns below hero: **main ~65%** (summary → Q&A → sources grid); **aside ~35%** (Fresha-style sticky card: sentiment repeat, provider counts, map link thumbnail, trust blurb). Collapse aside into main column below 900px (`st.columns` with order swap via CSS or single column on narrow).
- **R16.** **Q&A block** — bordered card with question as H4, answer with left accent bar; only if both `question` and `question_answer` set.
- **R17.** **Source filters** — move provider/type `segmented_control` into a **filter row** directly under “Review sources” with chip-style captions (Klook pills aesthetic via compact markdown/CSS); preserve current filter logic.
- **R18.** **Loading** — replace generic spinner with stepped status (“Resolving query → Searching web & video → Synthesizing…”) using `st.status` while `httpx` runs.
- **R19.** **Empty state** — keep suggestion cards; add one-line value prop under title; ensure sidebar CTA “Prove it” uses accent token.
- **R20.** **Accessibility** — sentiment not color-only (include text label); chip contrast ≥ 4.5:1 on white; no critical info in color alone.

## Design references (design intent)

| Pattern | Reference | Apply to Proofly |
|---|---|---|
| AI rollup banner | Nike — “What reviewers say” | R13 Nebius summary |
| Rating + histogram | Klaviyo / Codecademy | Future; stub space in aside (R15) |
| Filter pills | Klook — photo/rating chips | R17 combined filters |
| Trust sidebar | Fresha — “Reviews you can trust” | R15 aside trust blurb + degraded banner |
| Media forward grid | Klook photo gallery | Keep 16:9 thumbs on video cards (existing) |

Screens: Nike reviews PDP, Klaviyo review widget editor, Fresha reviews modal, Klook eSIM reviews tab.

## User scenarios (UX)

- **S4.** Given a successful hotel search, when results load, then the user sees hero sentiment + AI summary within one viewport without scrolling on 1440×900.
- **S5.** Given `degraded: true`, when results render, then a trust banner names failed sources before summary text.
- **S6.** Given combined results, when the user sets Provider=Oriane and Type=Video, then the grid updates and shows explicit zero-state copy if empty.
- **S7.** Given an optional question, when the answer returns, then Q&A appears immediately below the summary hero, above maps and long lists.

## Constraints

- Streamlit 1.29+ (`segmented_control`, `st.status` if available; fallback spinner)
- No new required API fields for R11–R20
- Reuse `reference.accent_color` when `reference` present
- Layout tokens fall back to the default accent when a reference color is absent

## Acceptance (UX amendment)

- Manual: 1440px wide — hero + summary visible without scroll; degraded run shows banner.
- Manual: filter chips + combined grid behave as today (no regression).
- `pytest backend/tests` still passes (no API change required).
- Optional: screenshot checklist in PR description (empty, success, degraded, filtered-empty).

## Assumptions

- Streamlit remains the UI shell; CSS via `unsafe_allow_html` is acceptable for tokens and hero.
- `reference_to_prototype` flow does not need this layout (review-summary only).

## Open questions

- `TBD` (owner: DESIGN): persist user theme preference — defer
- `TBD` (owner: SWE): `st.status` availability on deploy Streamlit version — fallback to spinner

## Spec review (UX pass)

Added R11–R20, design mapping, layout breakpoints, trust/degraded UX, loading steps. Removed jury-facing language. Synced input modes and categories with README.

## Plan

### Approach

Refactor `frontend/streamlit_app.py` only: extract `inject_design_tokens(reference)`, `render_hero_band()`, `render_trust_banner()`, `render_summary_module()`, `render_qa_card()`, `render_results_aside()`; reorder existing blocks to match R15; widen CSS for hero and aside.

### Mapping

| Spec | Location |
|---|---|
| R11–R14, R16–R19 | `frontend/streamlit_app.py` |
| R15 layout | same — column split after hero |
| R17 | existing filter controls — restyle |
| R20 | token colors + labels on sentiment |
| R12 accent | read `data["reference"]` |

### Files

- `frontend/streamlit_app.py` — primary
- `specs/proofly-prototype.md` — this amendment
- Optional: `README.md` — one sentence on UX layout (no screenshot required)

### Test strategy

- No new backend tests required
- Manual matrix: text / url / image paths; degraded fixture run; filter none; history restore

### Risks

| Risk | Mitigation |
|---|---|
| Streamlit column order on mobile | Single-column fallback below hero |
| CSS drift | One `PROOFLY_CSS` string, tokens only |
| Long aside on short results | Hide empty aside sections |

## Tasks

| ID | Task | Spec |
|---|---|---|
| T009 | Add design tokens + `inject_design_tokens()` | R11 |
| T010 | Hero band + reorder metrics | R12 |
| T011 | AI vs extractive summary modules | R13 |
| T012 | Trust / degraded banner | R14, R6 |
| T013 | Two-column layout + aside | R15, R20 |
| T014 | Q&A card component | R16 |
| T015 | Filter row styling + empty filter copy | R17, S6 |
| T016 | `st.status` loading steps + fallback | R18 |
| T017 | Empty state polish | R19 |
| T018 | Manual acceptance pass + README blurb | Acceptance |

- [x] **T001–T008** — review pipeline, API, tests, docs (prior converge)
- [x] **T009–T018** — UX/UI design refresh (this amendment)

## Converge (prior baseline)

| Spec | Proof | Result |
|---|---|---|
| R2–R5 | `test_review_summary_fixture_mode` | pass |
| R9 | `streamlit_app.py` | pass |
| R10 | `test_review_pipeline.py` | pass |

**Verdict (baseline):** `done` — API and pipeline match spec.

**Verdict (UX amendment):** `done` — T009–T018 implemented in `frontend/streamlit_app.py`.

### Traceability (UX)

| Spec | Proof | Result |
|---|---|---|
| R11–R20 | `frontend/streamlit_app.py` — tokens, hero, trust, layout, filters, loading | pass (manual) |
| R9 | Streamlit review path | pass |
| R10 | `pytest backend/tests` | pass |
