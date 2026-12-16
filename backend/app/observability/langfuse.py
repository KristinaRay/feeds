import asyncio
import logging
import threading
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager, suppress
from typing import Any, Literal

from app.config import Settings

logger = logging.getLogger(__name__)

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
_client_key: tuple[str, ...] | None = None
_client_lock = threading.Lock()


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
    # SDK shutdown drains the batch exporter; never flush on the request path.
    with suppress(Exception):
        client.shutdown()


def shutdown_langfuse() -> None:
    """Shut down the cached client and clear it so a later call can recreate it."""
    with _client_lock:
        _drop_client()


def get_langfuse(settings: Settings) -> Any | None:
    """Async requests only read the client warmed by the lifespan worker."""
    if not _configured(settings):
        return None
    key = (
        settings.langfuse_public_key or "",
        settings.langfuse_secret_key or "",
        settings.langfuse_host,
        settings.langfuse_environment,
        settings.langfuse_release,
    )
    if _client_key == key:
        return _client
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # Startup, feedback workers and the offline evaluator can initialize the SDK.
        with _client_lock:
            return _initialize_client(key)
    return None


def _initialize_client(key: tuple[str, ...]) -> Any | None:
    global _client, _client_key
    public, secret, host, environment, release = key
    if _client is not None and _client_key != key:
        _drop_client()
    if _client is None or _client_key != key:
        try:
            from langfuse import Langfuse

            _client = Langfuse(
                public_key=public,
                secret_key=secret,
                host=host,
                environment=environment,
                release=release,
            )
            _client_key = key
        except Exception:
            logger.debug("langfuse_init_failed", exc_info=True)
            return None
    return _client


def _drop_client() -> None:
    """Shut the cached client and drop prompt objects tied to it."""
    global _client, _client_key
    previous = _client
    _client = None
    _client_key = None
    if previous is not None:
        _shutdown_client(previous)
    from app.observability.prompt_sync import clear_prompt_cache

    clear_prompt_cache()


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


class _ObservationStack(ExitStack):
    """Notify the SDK of application errors, but never let it replace or suppress them."""

    def __exit__(self, *exc: Any) -> Literal[False]:
        with suppress(Exception):
            super().__exit__(*exc)
        return False


@contextmanager
def _observe(
    client: Any, *, attrs: dict[str, Any] | None = None, **kwargs: Any
) -> Generator[Any, None, None]:
    if client is None or isinstance(client, NoopSpan):
        yield NoopSpan()
        return
    with _ObservationStack() as stack:
        try:
            if attrs is not None:
                from langfuse import propagate_attributes

                stack.enter_context(propagate_attributes(**attrs))
            try:
                ctx = client.start_as_current_observation(**kwargs)
            except TypeError:
                if "prompt" not in kwargs:
                    raise
                del kwargs["prompt"]
                ctx = client.start_as_current_observation(**kwargs)
            handle = stack.enter_context(ctx)
        except Exception:
            logger.debug("langfuse_observation_failed", exc_info=True)
            stack.close()
            handle = NoopSpan()
        yield handle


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

    trace_tags = list(tags or [])
    trace_metadata = dict(metadata or {})
    if settings.langfuse_project:
        trace_tags.append(f"project:{settings.langfuse_project}")
        trace_metadata["langfuse_project"] = settings.langfuse_project
    trace_metadata["release"] = settings.langfuse_release
    attrs: dict[str, Any] = {
        "trace_name": name,
        "tags": trace_tags,
        "metadata": trace_metadata,
    }
    if session_id:
        attrs["session_id"] = session_id
    if user_id:
        attrs["user_id"] = user_id
    with _observe(lf, attrs=attrs, name=name, input=input or {}, metadata=trace_metadata) as root:
        yield root


def verify_langfuse(settings: Settings) -> str | None:
    """One-shot auth check against the Langfuse project. None = unconfigured."""
    lf = get_langfuse(settings)
    if lf is None:
        return None
    try:
        ok = lf.auth_check()
        project = settings.langfuse_project or "unknown"
        return f"ok project={project}" if ok else f"failed project={project}"
    except Exception as exc:  # noqa: BLE001 - optional SDK auth probe
        return f"error {exc}"


class _SafeObservation:
    """Protect clients that call generation.update() directly."""

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)

    def update(self, **fields: Any) -> "_SafeObservation":
        update_trace(self._handle, **fields)
        return self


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
    prompt: Any = None,
) -> Generator[Any, None, None]:
    """Child observation under the current OTel context (tool/generation/span)."""
    lf = get_langfuse(settings)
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
    if prompt is not None:
        kwargs["prompt"] = prompt
    with _observe(lf, **kwargs) as obs:
        yield obs if isinstance(obs, NoopSpan) else _SafeObservation(obs)


@contextmanager
def span(
    trace: Any,
    name: str,
    *,
    as_type: ObservationType = "span",
    **fields: Any,
) -> Generator[Any, None, None]:
    metadata = {k: v for k, v in fields.items() if k not in {"input", "output", "as_type"}}
    with _observe(
        trace, name=name, as_type=as_type, metadata=metadata or None, input=fields.get("input")
    ) as s:
        if fields.get("output") is not None:
            update_trace(s, output=fields["output"])
        yield s


def update_trace(trace: Any, **fields: Any) -> None:
    """Set trace-level fields (e.g. output) on the root span."""
    if trace is None:
        return
    with suppress(Exception):
        trace.update(**fields)


def trace_id_of(trace: Any) -> str | None:
    with suppress(Exception):
        tid = getattr(trace, "trace_id", None)
        return str(tid) if tid else None
    return None


def score_trace(
    trace: Any,
    *,
    name: str,
    value: float | int | bool,
    comment: str | None = None,
) -> None:
    if trace is None:
        return
    with suppress(Exception):
        trace.score_trace(name=name, value=float(value), comment=comment)


def mark_error(observation_handle: Any, message: str) -> None:
    update_trace(observation_handle, level="ERROR", status_message=message)


def set_observation_status(
    observation_handle: Any,
    *,
    execution: str,
    degradation: str,
    message: str | None = None,
) -> None:
    update_trace(
        observation_handle,
        metadata={"execution_status": execution, "degradation_status": degradation},
    )
    if execution == "error":
        mark_error(observation_handle, message or "error")


def finish_observation(
    observation_handle: Any,
    *,
    started: float,
    output: Any = None,
    metadata: dict[str, Any] | None = None,
    usage_details: dict[str, int] | None = None,
    cost_details: dict[str, float] | None = None,
) -> None:
    if observation_handle is None:
        return
    meta = dict(metadata or {})
    meta["latency_seconds"] = round(time.perf_counter() - started, 6)
    fields: dict[str, Any] = {"metadata": meta}
    if output is not None:
        fields["output"] = output
    if usage_details is not None:
        fields["usage_details"] = usage_details
    if cost_details is not None:
        fields["cost_details"] = cost_details
    update_trace(observation_handle, **fields)


def cost_details_for(settings: Settings, data: dict[str, Any]) -> dict[str, float] | None:
    input_price = settings.nebius_input_usd_per_million
    output_price = settings.nebius_output_usd_per_million
    if input_price is None or output_price is None:
        return None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    if not isinstance(prompt_tokens, int) or not isinstance(completion_tokens, int):
        return None
    return {
        "input": prompt_tokens / 1_000_000 * input_price,
        "output": completion_tokens / 1_000_000 * output_price,
    }


def trace_url(settings: Settings, trace_id: str | None) -> str | None:
    if not trace_id or not settings.langfuse_project_id:
        return None
    host = settings.langfuse_host.rstrip("/")
    return f"{host}/project/{settings.langfuse_project_id}/traces/{trace_id}"


def record_feedback(settings: Settings, trace_id: str, useful: bool) -> bool:
    client = get_langfuse(settings)
    if client is None:
        return False
    try:
        client.create_score(
            name="user_feedback",
            value=1.0 if useful else 0.0,
            trace_id=trace_id,
        )
    except Exception:  # noqa: BLE001 - feedback must not fail a request
        logger.warning("langfuse_feedback_failed", extra={"extra_fields": {"trace_id": trace_id}})
        return False
    return True
