"""Integración básica con webhooks de Botmaker."""
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException
from pydantic import BaseModel

from api.models import BotmakerActionRequest, BotmakerSyncRequest
from config.settings import settings
from langgraph_core import run_pipeline

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook-botmaker"])


@router.post("/botmaker")
async def botmaker_webhook(
    background_tasks: BackgroundTasks,
    payload: dict,
    auth_bm_token: Optional[str] = Header(default=None, alias="auth-bm-token"),
):
    if not auth_bm_token or auth_bm_token != settings.BM_WEBHOOK_TOKEN:
        raise HTTPException(status_code=401, detail="Token inválido")

    user_id = str(payload.get("user_id") or payload.get("contactId") or "botmaker")
    query = str(payload.get("query") or payload.get("text") or "").strip()
    if query:
        background_tasks.add_task(run_pipeline, user_id=user_id, query=query)
    return {"status": "ok"}


@router.post("/botmaker/sync")
async def botmaker_webhook_sync(
    request: BotmakerSyncRequest,
    auth_bm_token: Optional[str] = Header(default=None, alias="auth-bm-token"),
):
    if auth_bm_token and auth_bm_token != settings.BM_WEBHOOK_TOKEN:
        raise HTTPException(status_code=401, detail="Token inválido")

    result = await run_pipeline(user_id=request.user_id, query=request.query)
    return {
        "status": "ok",
        "user_id": request.user_id,
        "response": result.get("response", ""),
        "tokens": result.get("tokens", 0),
        "error": result.get("error"),
        "metadata": result.get("metadata", {}),
    }


@router.post("/botmaker/action")
async def botmaker_action(request: BotmakerActionRequest):
    return {"status": "ok", "user_id": request.user_id, "action": request.action}
