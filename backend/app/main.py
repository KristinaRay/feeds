import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.routes import router
from app.config import get_settings
from app.observability.langfuse import get_langfuse, verify_langfuse
from app.observability.log import configure_logging, log_event

configure_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    status = await asyncio.to_thread(verify_langfuse, get_settings())
    if status is not None:
        log_event(logger, "langfuse_auth_check", status=status)
    yield
    lf = get_langfuse(get_settings())
    if lf is not None:
        try:
            lf.shutdown()
        except (OSError, ValueError, TypeError, AttributeError):
            pass


app = FastAPI(title="Proofly", version="0.1.0", lifespan=lifespan)
app.include_router(router)


@app.get("/health")
async def health() -> dict[str, str | None]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.app_name,
        "langfuse_project": settings.langfuse_project,
    }


@app.get("/metrics")
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
