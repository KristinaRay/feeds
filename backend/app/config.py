import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILES: tuple[str, ...] | None = (
    None if os.getenv("PROOFLY_TEST") == "1" else (".env", "../.env")
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        extra="ignore",
    )

    app_name: str = "proofly"
    oriane_api_base_url: str | None = None
    oriane_api_key: str | None = None
    oriane_max_video_results: int = 20
    oriane_video_projection: str = "full"
    tavily_api_key: str | None = None
    tavily_mcp_url: str | None = None
    tavily_mcp_mode: str = "remote"
    tavily_api_base_url: str = "https://api.tavily.com"
    tavily_max_general_results: int = 10
    tavily_max_video_results: int = 20
    nebius_api_key: str | None = None
    nebius_base_url: str = "https://api.tokenfactory.nebius.com/v1"
    nebius_vision_model: str = "Qwen/Qwen2.5-VL-72B-Instruct"
    nebius_research_model: str | None = None
    google_maps_api_key: str | None = None
    google_places_base_url: str = "https://places.googleapis.com/v1"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_project: str | None = None
    langfuse_project_id: str | None = None
    langfuse_environment: str = "development"
    langfuse_release: str = "0.1.0"
    langfuse_prompt_sync: bool = True
    nebius_input_usd_per_million: float | None = None
    nebius_output_usd_per_million: float | None = None
    version_tag: str | None = None
    request_timeout_sec: float = 8.0
    # Reserve response/transport time inside Streamlit's 60-second read timeout.
    review_timeout_sec: float = Field(default=50.0, gt=0, le=55)
    database_url: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
