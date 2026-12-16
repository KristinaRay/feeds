from fastapi import APIRouter, HTTPException, Query

from app import store

router = APIRouter(prefix="/history")


@router.get("/")
def list_history(
    limit: int = Query(default=15, ge=1, le=50),
    session_id: str | None = Query(default=None, max_length=128),
    include_result: bool = True,
) -> dict[str, list[dict]]:
    try:
        items = store.list_runs(limit=limit, session_id=session_id, include_result=include_result)
        return {"items": items}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="history_unavailable") from exc


@router.get("/{run_id}")
def get_history(run_id: str, compact: bool = False) -> dict:
    try:
        item = store.get_run(run_id, compact=compact)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="history_unavailable") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="history_not_found")
    return item


@router.delete("/{run_id}")
def delete_history_item(run_id: str) -> dict[str, bool]:
    try:
        deleted = store.delete_run(run_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="history_unavailable") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="history_not_found")
    return {"deleted": True}


@router.delete("/")
def clear_history() -> dict[str, int]:
    try:
        deleted = store.clear_runs()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="history_unavailable") from exc
    return {"deleted": deleted}
