from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, Literal

from app.config import Settings

ObservationType = Literal[
    "span",
    "generation",
    "tool",
    "chain",
    "agent",
    "retriever",
    "evaluator",
    "guardrail",
    "embedding",
]

_client: Any = None
_client_key: tuple[str, str, str] | None = None


class NoopSpan:
    trace_id: str | None = None

    def end(self, **_: Any) -> None:
        pass

    def update(self, **_: Any) -> "NoopSpan":
        return self

    def score_trace(self, **_: Any) -> None:
        pass


def _configured(settings: Settings) -> bool:
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key)


def _shutdown_client(client: Any) -> None:
    try:
        client.shutdown()
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def shutdown_langfuse() -> None:
    """Shut down the cached client and clear it so a later call can recreate it."""
    global _client, _client_key
    client = _client
    _client = None
    _client_key = None
    if client is not None:
        _shutdown_client(client)


def get_langfuse(settings: Settings) -> Any | None:
    """Singleton Langfuse client per (public, secret, host) tuple."""
    global _client, _client_key
    if not _configured(settings):
        return None
    public = settings.langfuse_public_key or ""
    secret = settings.langfuse_secret_key or ""
    host = settings.langfuse_host
    key = (public, secret, host)
    if _client is not None and _client_key != key:
        previous = _client
        _client = None
        _client_key = None
        _shutdown_client(previous)
    if _client is None or _client_key != key:
        try:
            from langfuse import Langfuse

            _client = Langfuse(public_key=public, secret_key=secret, host=host)
            _client_key = key
        except (ImportError, OSError, ValueError, TypeError, AttributeError):
            return None
    return _client


def redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy chat messages for Langfuse input (strip embedded image payloads)."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            parts: list[dict[str, Any]] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "image_url":
                    parts.append({"type": "image_url", "image_url": "[base64 omitted]"})
                else:
                    parts.append(part)
            out.append({**msg, "content": parts})
        else:
            out.append(msg)
    return out


def usage_from_completion(data: dict[str, Any]) -> dict[str, int] | None:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    details: dict[str, int] = {}
    for src_key, dst_key in (
        ("prompt_tokens", "input"),
        ("completion_tokens", "output"),
        ("total_tokens", "total"),
    ):
        val = usage.get(src_key)
        if isinstance(val, int):
            details[dst_key] = val
    return details or None


@contextmanager
def pipeline_trace(
    settings: Settings,
    name: str,
    metadata: dict[str, Any] | None = None,
    input: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    *,
    session_id: str | None = None,
    user_id: str | None = None,
) -> Generator[Any, None, None]:
    """Root observation for one pipeline run (root span = Langfuse trace)."""
    lf = get_langfuse(settings)
    if lf is None:
        yield NoopSpan()
        return

    try:
        from langfuse import propagate_attributes as _pa
    except ImportError:
        yield NoopSpan()
        return

    trace_tags = list(tags or [])
    trace_metadata = dict(metadata or {})
    if settings.langfuse_project:
        trace_tags.append(f"project:{settings.langfuse_project}")
        trace_metadata["langfuse_project"] = settings.langfuse_project
    attrs: dict[str, Any] = {
        "trace_name": name,
        "tags": trace_tags,
        "metadata": trace_metadata,
    }
    if session_id:
        attrs["session_id"] = session_id
    if user_id:
        attrs["user_id"] = user_id
    attrs_ctx = _pa(**attrs)

    with attrs_ctx, lf.start_as_current_observation(
        name=name, input=input or {}, metadata=trace_metadata
    ) as root:
        yield root
    lf.flush()


def verify_langfuse(settings: Settings) -> str | None:
    """One-shot auth check against the Langfuse project. None = unconfigured."""
    lf = get_langfuse(settings)
    if lf is None:
        return None
    try:
        ok = lf.auth_check()
        project = settings.langfuse_project or "unknown"
        return f"ok project={project}" if ok else f"failed project={project}"
    except (ImportError, OSError, ValueError, TypeError, AttributeError) as exc:
        return f"error {exc}"


@contextmanager
def observation(
    settings: Settings,
    name: str,
    *,
    as_type: ObservationType = "span",
    input: Any = None,
    metadata: dict[str, Any] | None = None,
    model: str | None = None,
    model_parameters: dict[str, Any] | None = None,
) -> Generator[Any, None, None]:
    """Child observation under the current OTel context (tool/generation/span)."""
    lf = get_langfuse(settings)
    if lf is None:
        yield NoopSpan()
        return
    kwargs: dict[str, Any] = {
        "name": name,
        "as_type": as_type,
        "metadata": metadata or None,
    }
    if input is not None:
        kwargs["input"] = input
    if model:
        kwargs["model"] = model
    if model_parameters:
        kwargs["model_parameters"] = model_parameters
    try:
        ctx = lf.start_as_current_observation(**kwargs)
    except (TypeError, ValueError, AttributeError):
        yield NoopSpan()
        return
    with ctx as obs:
        yield obs


@contextmanager
def span(
    trace: Any,
    name: str,
    *,
    as_type: ObservationType = "span",
    **fields: Any,
) -> Generator[Any, None, None]:
    if trace is None:
        yield NoopSpan()
        return
    metadata = {k: v for k, v in fields.items() if k not in {"input", "output", "as_type"}}
    try:
        ctx = trace.start_as_current_observation(
            name=name,
            as_type=as_type,
            metadata=metadata or None,
            input=fields.get("input"),
        )
    except AttributeError:
        yield NoopSpan()
        return
    with ctx as s:
        if fields.get("output") is not None:
            try:
                s.update(output=fields["output"])
            except (AttributeError, TypeError, ValueError):
                pass
        yield s


def update_trace(trace: Any, **fields: Any) -> None:
    """Set trace-level fields (e.g. output) on the root span."""
    if trace is None:
        return
    try:
        trace.update(**fields)
    except (AttributeError, TypeError, ValueError):
        pass


def trace_id_of(trace: Any) -> str | None:
    if trace is None:
        return None
    tid = getattr(trace, "trace_id", None)
    return str(tid) if tid else None


def score_trace(
    trace: Any,
    *,
    name: str,
    value: float | int | bool,
    comment: str | None = None,
) -> None:
    if trace is None:
        return
    try:
        trace.score_trace(name=name, value=float(value), comment=comment)
    except (AttributeError, TypeError, ValueError):
        pass
