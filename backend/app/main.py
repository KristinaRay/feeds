import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import store
from app.api.routes import router
from app.config import Settings, get_settings
from app.observability.langfuse import shutdown_langfuse, verify_langfuse
from app.observability.log import configure_logging, log_event, request_id_var
from app.observability.prompt_sync import sync_prompts

configure_logging()
logger = logging.getLogger(__name__)


def _prepare_tracing(settings: Settings) -> None:
    # Code prompts work even during the initial remote mirror sync.
    for operation in (verify_langfuse, sync_prompts):
        try:
            status = operation(settings)
            if status is not None:
                log_event(logger, "langfuse_auth_check", status=status)
        except Exception:
            logger.exception("optional_tracing_startup_failed")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()
    await asyncio.to_thread(store.init, settings)
    tracing = asyncio.create_task(asyncio.to_thread(_prepare_tracing, settings))
    try:
        yield
    finally:
        await tracing
        await asyncio.to_thread(shutdown_langfuse)
        await asyncio.to_thread(store.reset)


app = FastAPI(title="Proofly", version="0.1.0", lifespan=lifespan)
app.include_router(router)


@app.middleware("http")
async def request_id_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    incoming = (request.headers.get("X-Request-ID") or "").strip()
    request_id = incoming if incoming and len(incoming) <= 128 else uuid.uuid4().hex
    token = request_id_var.set(request_id)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = request_id
    return response


@app.get("/health")
def health() -> dict[str, str | None]:
    settings = get_settings()
    database = store.ping() if store.status() != "disabled" else "disabled"
    return {
        "status": "ok",
        "service": settings.app_name,
        "langfuse_project": settings.langfuse_project,
        "database": database,
    }


@app.get("/metrics")
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
