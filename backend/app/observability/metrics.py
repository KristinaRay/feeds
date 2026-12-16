from prometheus_client import Counter, Histogram

REQUESTS = Counter(
    "proofly_requests_total",
    "Total API requests",
    ["endpoint", "status"],
)
PIPELINE_LATENCY = Histogram(
    "proofly_pipeline_latency_seconds",
    "Pipeline end-to-end latency",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 60.0),
)
FALLBACKS = Counter(
    "proofly_fallback_total",
    "Fallbacks used per pipeline step and source",
    ["source"],
)
UPSTREAM_ERRORS = Counter(
    "proofly_upstream_errors_total",
    "Upstream fetch failures",
    ["source"],
)
DB_OPS = Counter(
    "proofly_db_ops_total",
    "History database operations",
    ["op", "status"],
)
DB_ERRORS = Counter(
    "proofly_db_errors_total",
    "History database failures",
    ["op"],
)
