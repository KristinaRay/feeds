from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from app.config import Settings


class NoopSpan:
    def end(self, **_: Any) -> None:
        pass

    def update(self, **_: Any) -> "NoopSpan":
        return self


def _configured(settings: Settings) -> bool:
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key)


@contextmanager
def pipeline_trace(
    settings: Settings,
    name: str,
    metadata: dict[str, Any] | None = None,
    input: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> Generator[Any, None, None]:
    """Root observation for one pipeline run (root span = Langfuse trace).

    Compatible with langfuse>=3 OTel API; yields None when unconfigured or the
    SDK is unavailable so the pipeline never depends on tracing.
    """
    if not _configured(settings):
        yield None
        return

    try:
        from langfuse import Langfuse
        from langfuse import propagate_attributes as _pa

        lf = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
        )
        trace_tags = list(tags or [])
        trace_metadata = dict(metadata or {})
        if settings.langfuse_project:
            trace_tags.append(f"project:{settings.langfuse_project}")
            trace_metadata["langfuse_project"] = settings.langfuse_project
        attrs_ctx = _pa(
            trace_name=name,
            tags=trace_tags,
            metadata=trace_metadata,
        )
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        yield None
        return

    with attrs_ctx, lf.start_as_current_observation(
        name=name, input=input or {}, metadata=trace_metadata
    ) as root:
        yield root
    lf.flush()


def verify_langfuse(settings: Settings) -> str | None:
    """One-shot auth check against the Langfuse project. None = unconfigured."""
    if not _configured(settings):
        return None
    try:
        from langfuse import Langfuse

        lf = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
        )
        ok = lf.auth_check()
        lf.shutdown()
        project = settings.langfuse_project or "unknown"
        return f"ok project={project}" if ok else f"failed project={project}"
    except (ImportError, OSError, ValueError, TypeError, AttributeError) as exc:
        return f"error {exc}"


@contextmanager
def span(trace: Any, name: str, **metadata: Any) -> Generator[Any, None, None]:
    if trace is None:
        yield NoopSpan()
        return
    try:
        ctx = trace.start_as_current_observation(
            name=name, metadata=metadata or None
        )
    except AttributeError:
        yield NoopSpan()
        return
    with ctx as s:
        yield s


def update_trace(trace: Any, **fields: Any) -> None:
    """Set trace-level fields (e.g. output) on the root span."""
    if trace is None:
        return
    try:
        trace.update(**fields)
    except (AttributeError, TypeError, ValueError):
        pass
