from contextlib import contextmanager
from typing import Any

import pytest

from app.config import Settings
from app.observability import prompt_sync
from app.prompts import PROMPTS


class _Prompt:
    def __init__(self, text: str, version: int) -> None:
        self.prompt = text
        self.version = version


class _Conflict(RuntimeError):
    status_code = 409


class _Missing(RuntimeError):
    status_code = 404


class _FakeLangfuse:
    def __init__(self) -> None:
        self.stored: dict[str, _Prompt] = {}
        self.creates: list[str] = []
        self.conflict_names: set[str] = set()

    def get_prompt(self, name: str, **_kwargs: object) -> _Prompt:
        if name not in self.stored:
            raise _Missing(name)
        return self.stored[name]

    def create_prompt(
        self,
        *,
        name: str,
        prompt: str,
        labels: list[str],
        type: str = "text",
    ) -> _Prompt:
        self.creates.append(name)
        if name in self.conflict_names:
            raise _Conflict(name)
        version = 1 if name not in self.stored else self.stored[name].version + 1
        created = _Prompt(prompt, version)
        self.stored[name] = created
        return created


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        langfuse_public_key="pk-test",
        langfuse_secret_key="sk-test",
        langfuse_host="https://cloud.langfuse.com",
        langfuse_prompt_sync=True,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(autouse=True)
def _clear_cache():
    prompt_sync.clear_prompt_cache()
    yield
    prompt_sync.clear_prompt_cache()


def _install(monkeypatch: pytest.MonkeyPatch, client: _FakeLangfuse) -> None:
    monkeypatch.setattr(prompt_sync, "get_langfuse", lambda _settings: client)


def test_sync_is_idempotent_when_text_matches(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    for name, text in PROMPTS.items():
        client.stored[name] = _Prompt(text, 3)
    _install(monkeypatch, client)

    prompt_sync.sync_prompts(_settings())
    prompt_sync.sync_prompts(_settings())

    assert client.creates == []
    fields, linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-category")
    assert fields["prompt_version"] == 3
    assert fields["prompt_name"] == "proofly-category"
    assert fields["prompt_synced_at"]
    assert linked is client.stored["proofly-category"]


def test_sync_creates_missing_prompt(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    _install(monkeypatch, client)

    prompt_sync.sync_prompts(_settings())

    assert client.creates == list(PROMPTS)
    fields, _linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-qa")
    assert fields["prompt_version"] == 1


def test_sync_creates_one_version_when_text_differs(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    client.stored["proofly-category"] = _Prompt("old template", 2)
    for name, text in PROMPTS.items():
        if name != "proofly-category":
            client.stored[name] = _Prompt(text, 1)
    _install(monkeypatch, client)

    prompt_sync.sync_prompts(_settings())

    assert client.creates == ["proofly-category"]
    fields, _linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-category")
    assert fields["prompt_version"] == 3
    assert client.stored["proofly-category"].prompt == PROMPTS["proofly-category"]


def test_create_conflict_with_matching_refetch_is_cached(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    text = PROMPTS["proofly-category"]
    client.stored["proofly-category"] = _Prompt(text, 5)
    client.conflict_names.add("proofly-category")
    for name, body in PROMPTS.items():
        if name != "proofly-category":
            client.stored[name] = _Prompt(body, 1)
    _install(monkeypatch, client)

    # Remote text differs on the first fetch, then matches after the conflict.
    fetches = {"proofly-category": 0}
    original = client.get_prompt

    def get_prompt(name: str, **kwargs: object) -> _Prompt:
        if name == "proofly-category":
            fetches[name] += 1
            if fetches[name] == 1:
                return _Prompt("someone else", 4)
        return original(name, **kwargs)

    client.get_prompt = get_prompt  # type: ignore[method-assign]

    prompt_sync.sync_prompts(_settings())

    assert client.creates.count("proofly-category") == 1
    fields, _linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-category")
    assert fields["prompt_version"] == 5


def test_conflict_mismatch_keeps_previous_cache(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    previous = _Prompt(PROMPTS["proofly-category"], 4)
    prompt_sync._cache["proofly-category"] = prompt_sync.CachedPrompt(
        client=previous,
        version=4,
        synced_at="2026-12-15T00:00:00Z",
    )
    client.stored["proofly-category"] = _Prompt("remote differs", 9)
    client.conflict_names.add("proofly-category")
    for name, text in PROMPTS.items():
        if name != "proofly-category":
            client.stored[name] = _Prompt(text, 1)
    _install(monkeypatch, client)

    prompt_sync.sync_prompts(_settings())

    fields, linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-category")
    assert fields["prompt_version"] == 4
    assert fields["prompt_synced_at"] == "2026-12-15T00:00:00Z"
    assert linked is previous


def test_fetch_error_keeps_previous_cache(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    previous = _Prompt(PROMPTS["proofly-vision"], 2)
    prompt_sync._cache["proofly-vision"] = prompt_sync.CachedPrompt(
        client=previous,
        version=2,
        synced_at="2026-12-15T01:00:00Z",
    )

    def get_prompt(name: str, **_kwargs: object) -> _Prompt:
        raise RuntimeError("langfuse down")

    client.get_prompt = get_prompt  # type: ignore[method-assign]
    _install(monkeypatch, client)

    prompt_sync.sync_prompts(_settings())

    assert client.creates == []
    fields, linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-vision")
    assert fields["prompt_version"] == 2
    assert linked is previous


def test_sync_disabled_does_not_create(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    _install(monkeypatch, client)
    prompt_sync._cache["proofly-summary"] = prompt_sync.CachedPrompt(
        client=_Prompt(PROMPTS["proofly-summary"], 7),
        version=7,
        synced_at="2026-12-15T02:00:00Z",
    )

    prompt_sync.sync_prompts(_settings(langfuse_prompt_sync=False))

    assert client.creates == []
    fields, _linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-summary")
    assert fields["prompt_version"] == 7


def test_lock_skip_does_not_clear_cache(monkeypatch: pytest.MonkeyPatch):
    client = _FakeLangfuse()
    _install(monkeypatch, client)
    previous = _Prompt(PROMPTS["proofly-qa"], 6)
    prompt_sync._cache["proofly-qa"] = prompt_sync.CachedPrompt(
        client=previous,
        version=6,
        synced_at="2026-12-15T03:00:00Z",
    )

    @contextmanager
    def skip_lock(_key: int):
        yield False

    monkeypatch.setattr(prompt_sync, "try_advisory_lock", skip_lock)

    prompt_sync.sync_prompts(
        _settings(database_url="postgresql+psycopg://proofly:proofly@localhost/proofly")
    )

    assert client.creates == []
    fields, linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-qa")
    assert fields["prompt_version"] == 6
    assert linked is previous


def test_unlinked_prompt_omits_version():
    fields, linked = prompt_sync.prompt_generation_fields(_settings(), "proofly-category")
    assert linked is None
    assert fields["prompt_name"] == "proofly-category"
    assert "prompt_version" not in fields
    assert "prompt_synced_at" not in fields


def test_unconfigured_sync_is_a_noop():
    prompt_sync.sync_prompts(Settings())


@pytest.mark.parametrize("failure", ["fetch", "create", "refetch", "version"])
def test_sdk_failure_preserves_cache_and_continues(monkeypatch, failure):
    class SDKError(Exception):
        pass

    class BrokenPrompt:
        prompt = PROMPTS["proofly-category"]

        @property
        def version(self):
            raise SDKError("unreadable")

    class Client(_FakeLangfuse):
        def get_prompt(self, name, **kwargs):
            if name == "proofly-category":
                if failure == "fetch" or (failure == "refetch" and name in self.creates):
                    raise SDKError("offline")
                if failure == "version":
                    return BrokenPrompt()
            return super().get_prompt(name, **kwargs)

        def create_prompt(self, **kwargs):
            if failure == "create" and kwargs["name"] == "proofly-category":
                raise SDKError("offline")
            return super().create_prompt(**kwargs)

    client = Client()
    _install(monkeypatch, client)
    previous = prompt_sync.CachedPrompt(_Prompt("cached", 2), 2, "previous")
    prompt_sync._cache["proofly-category"] = previous
    prompt_sync.sync_prompts(_settings())
    assert prompt_sync._cache["proofly-category"] is previous
    assert "proofly-qa" in prompt_sync._cache
    if failure == "fetch":
        assert "proofly-category" not in client.creates
