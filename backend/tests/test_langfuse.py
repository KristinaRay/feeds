import asyncio
import threading
from unittest.mock import MagicMock

import langfuse
import pytest

from app.config import Settings
from app.observability import langfuse as lfmod


class _FakeLangfuse:
    instances: list["_FakeLangfuse"] = []

    def __init__(self, public_key: str, secret_key: str, host: str, **_kwargs: object) -> None:
        self.public_key = public_key
        self.secret_key = secret_key
        self.host = host
        self.shutdown_calls = 0
        self.instances.append(self)

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def _settings(*, langfuse_host: str = "https://cloud.langfuse.com") -> Settings:
    return Settings(
        langfuse_public_key="pk-test",
        langfuse_secret_key="sk-test",
        langfuse_host=langfuse_host,
    )


def test_shutdown_langfuse_clears_cached_client(monkeypatch):
    _FakeLangfuse.instances = []
    monkeypatch.setattr(lfmod, "_client", None)
    monkeypatch.setattr(lfmod, "_client_key", None)

    import langfuse as langfuse_pkg

    monkeypatch.setattr(langfuse_pkg, "Langfuse", _FakeLangfuse)

    first = lfmod.get_langfuse(_settings())
    assert first is _FakeLangfuse.instances[0]
    lfmod.shutdown_langfuse()
    assert first.shutdown_calls == 1
    assert lfmod._client is None
    assert lfmod._client_key is None

    second = lfmod.get_langfuse(_settings())
    assert second is not first
    assert len(_FakeLangfuse.instances) == 2


def test_langfuse_reconfigure_shuts_down_previous_client(monkeypatch):
    _FakeLangfuse.instances = []
    monkeypatch.setattr(lfmod, "_client", None)
    monkeypatch.setattr(lfmod, "_client_key", None)

    import langfuse as langfuse_pkg

    monkeypatch.setattr(langfuse_pkg, "Langfuse", _FakeLangfuse)

    first = lfmod.get_langfuse(_settings())
    second = lfmod.get_langfuse(_settings(langfuse_host="https://langfuse.example"))
    assert second is not first
    assert first.shutdown_calls == 1
    assert lfmod._client is second


@pytest.fixture
def sdk(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(lfmod, "_client", None)
    monkeypatch.setattr(lfmod, "_client_key", None)
    monkeypatch.setattr(langfuse, "Langfuse", lambda **kwargs: client)
    monkeypatch.setattr(langfuse, "propagate_attributes", MagicMock())
    return client


def test_trace_leaves_export_batched_until_shutdown(sdk):
    for _ in range(2):
        with lfmod.pipeline_trace(_settings(), "review") as root:
            lfmod.update_trace(root, output="done")
    ctx = sdk.start_as_current_observation.return_value
    assert ctx.__enter__.return_value.update.call_count == 2
    assert ctx.__exit__.call_count == 2
    sdk.flush.assert_not_called()
    sdk.shutdown.assert_not_called()
    lfmod.shutdown_langfuse()
    sdk.shutdown.assert_called_once()


async def test_cold_trace_never_constructs_sdk_on_event_loop(sdk, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []
    event_loop_thread = threading.get_ident()

    def construct(**kwargs):
        calls.append(threading.get_ident())
        started.set()
        if threading.get_ident() != event_loop_thread:
            release.wait(timeout=3)
        return sdk

    monkeypatch.setattr(langfuse, "Langfuse", construct)
    settings = _settings()
    warmup = asyncio.create_task(asyncio.to_thread(lfmod.get_langfuse, settings))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        with lfmod.pipeline_trace(settings, "cold") as trace:
            assert isinstance(trace, lfmod.NoopSpan)
    finally:
        release.set()
        await warmup
    assert len(calls) == 1 and calls[0] != event_loop_thread
    assert lfmod.get_langfuse(settings) is sdk


def _context(kind, sdk):
    if kind == "root":
        return lfmod.pipeline_trace(_settings(), "review")
    if kind == "child":
        return lfmod.observation(_settings(), "tool")
    return lfmod.span(sdk, "span")


@pytest.mark.parametrize("kind", ["root", "child", "span"])
@pytest.mark.parametrize("failure", ["start", "enter", "exit"])
def test_sdk_context_failure_runs_body_once(sdk, kind, failure):
    start = sdk.start_as_current_observation
    ctx = start.return_value
    steps = {"start": start, "enter": ctx.__enter__, "exit": ctx.__exit__}
    steps[failure].side_effect = RuntimeError("offline")
    calls = []
    with _context(kind, sdk) as handle:
        calls.append(handle)
    assert len(calls) == 1
    if failure != "exit":
        assert isinstance(handle, lfmod.NoopSpan)
    if kind == "root":
        langfuse.propagate_attributes.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize("kind", ["root", "child", "span"])
@pytest.mark.parametrize("error", [ValueError("pipeline"), asyncio.CancelledError()])
def test_sdk_exit_cannot_mask_application_failure(sdk, kind, error):
    ctx = sdk.start_as_current_observation.return_value
    ctx.__exit__.side_effect = RuntimeError("export failed")
    with pytest.raises(type(error)) as caught, _context(kind, sdk):
        raise error
    assert caught.value is error
    assert ctx.__exit__.call_args.args[-2] is error


def test_attribute_context_cannot_suppress_application_failure(sdk):
    langfuse.propagate_attributes.return_value.__exit__.return_value = True
    with pytest.raises(RuntimeError, match="pipeline"), lfmod.pipeline_trace(_settings(), "root"):
        raise RuntimeError("pipeline")


def test_attribute_setup_failure_is_optional(sdk):
    langfuse.propagate_attributes.return_value.__enter__.side_effect = RuntimeError("offline")
    with lfmod.pipeline_trace(_settings(), "review") as root:
        assert isinstance(root, lfmod.NoopSpan)


def test_sdk_creation_and_shutdown_fail_open(sdk, monkeypatch):
    lfmod.get_langfuse(_settings())
    sdk.shutdown.side_effect = RuntimeError("offline")
    lfmod.shutdown_langfuse()
    monkeypatch.setattr(langfuse, "Langfuse", MagicMock(side_effect=RuntimeError("offline")))
    assert lfmod.get_langfuse(_settings()) is None


def test_sdk_writes_and_auth_fail_open(sdk):
    sdk.auth_check.side_effect = RuntimeError("offline")
    sdk.create_score.side_effect = RuntimeError("offline")
    assert lfmod.verify_langfuse(_settings()).startswith("error")
    assert lfmod.record_feedback(_settings(), "abc", True) is False
    handle = sdk.start_as_current_observation.return_value.__enter__.return_value
    handle.update.side_effect = handle.score_trace.side_effect = RuntimeError("offline")
    with lfmod.span(sdk, "tool", output="result") as child:
        lfmod.finish_observation(child, started=0)
        lfmod.set_observation_status(child, execution="error", degradation="none")
        lfmod.update_trace(child, output="result")
        lfmod.score_trace(child, name="judge", value=1)
    with lfmod.observation(_settings(), "generation") as generation:
        generation.update(output="answer")
