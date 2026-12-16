"""Nebius prompt templates. Code is the source of truth; Langfuse mirrors these."""

CATEGORY_PROMPT = (
    "Classify this review search.\n"
    "Categories:\n"
    "- product: a physical or consumer product\n"
    "- event: a concert, conference, show, or other event\n"
    "- bank: a bank, card, or banking service\n"
    "- hotel: a hotel, inn, or lodging stay\n"
    "- restaurant: a restaurant, cafe, or dining place\n"
    "- app: a software application or mobile app\n"
    "- movie: a film or movie\n"
    "- book: a book or novel\n"
    "- course: an online course or class\n"
    "- destination: a city, country, or travel destination\n"
    "- news: a news story, claim, or fact check\n"
    "Use the name, link, hint, image label, and question together.\n"
    "Choose the category of the thing being searched, not related source material.\n"
    "A film title is a movie even when the film adapts a book.\n"
    "A question about a film, sequel, cast, or director selects movie.\n"
    "If the question names the kind of thing, such as hotel, movie, or restaurant, "
    "use that category and set ambiguous to false.\n"
    "Set ambiguous to true only when the query could reasonably be a search "
    "for more than one kind of thing.\n"
    "A short shared name with no clue, such as Dune alone, is ambiguous.\n"
    'Return JSON only: {{"category": "<category>", "ambiguous": true}}.\n\n'
    "Query:\n{query}"
)

VISION_PROMPT = (
    "Identify the {entity} shown in this image. Return JSON only: "
    '{{"name": "<brand/product/place name or best short description>", '
    '"details": "<one sentence of visible context such as model, location, or text '
    'on the item>"}}. '
    "No markdown, no extra keys."
)

SUMMARY_PROMPT = (
    "You synthesize an overall review report for this {entity} using ONLY the snippets "
    "below (text pages and video descriptions). Do not invent facts. "
    "Return JSON only:\n"
    '{{"overall_review": "<4-6 sentences covering consensus, split views, and who it suits>", '
    '"overall_sentiment": "positive|negative|mixed", '
    '"themes": ["<up to 5 short theme labels>"], '
    '"pros": ["<up to 4 concrete pros>"], "cons": ["<up to 4 concrete cons>"]}}\n\n'
    "Entity: {label}\n"
    "Snippets ({count}):\n{context}"
)

QA_PROMPT = (
    "You answer one user question about a {entity} using only the review snippets below. "
    "Be concise (2-3 sentences), cite the strongest signal, and say when evidence is thin.\n\n"
    "Entity: {label}\n"
    "Question: {question}\n\n"
    "Snippets:\n{context}"
)

PROMPTS: dict[str, str] = {
    "proofly-category": CATEGORY_PROMPT,
    "proofly-vision": VISION_PROMPT,
    "proofly-summary": SUMMARY_PROMPT,
    "proofly-qa": QA_PROMPT,
}

_LABELS = {
    "category": "proofly-category",
    "vision": "proofly-vision",
    "summary": "proofly-summary",
    "qa": "proofly-qa",
}


def prompt_name_for_label(label: str | None) -> str | None:
    if not label:
        return None
    return _LABELS.get(label)
