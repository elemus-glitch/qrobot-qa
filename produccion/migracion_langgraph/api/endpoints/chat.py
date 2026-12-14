"""Endpoints de chat (síncrono y streaming SSE)."""
import json
import logging
from typing import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from api.models import ChatRequest, ChatResponse
from langgraph_core import run_pipeline

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
@router.post("/chat/", response_model=ChatResponse, include_in_schema=False)
async def chat(request: ChatRequest):
    result = await run_pipeline(user_id=request.user_id, query=request.query)
    return ChatResponse(
        user_id=request.user_id,
        response=result.get("response", ""),
        tokens=result.get("tokens", 0),
        error=result.get("error"),
        metadata=result.get("metadata", {}),
    )


async def _stream_response(request: ChatRequest) -> AsyncIterator[str]:
    try:
        result = await run_pipeline(user_id=request.user_id, query=request.query)
        payload = {
            "type": "final",
            "response": result.get("response", ""),
            "tokens": result.get("tokens", 0),
            "error": result.get("error"),
            "metadata": result.get("metadata", {}),
        }
    except Exception as exc:  # pragma: no cover - defensive
        payload = {"type": "error", "error": str(exc)}
    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    return StreamingResponse(
        _stream_response(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
