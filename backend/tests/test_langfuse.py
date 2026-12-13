from app.config import Settings
from app.observability import langfuse as lfmod


class _FakeLangfuse:
    instances: list["_FakeLangfuse"] = []

    def __init__(self, public_key: str, secret_key: str, host: str) -> None:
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
