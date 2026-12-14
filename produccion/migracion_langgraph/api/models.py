"""Modelos Pydantic de la API."""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str
    graph_compiled: bool
    checkpointer_type: str
    version: str


class ChatRequest(BaseModel):
    user_id: str = Field(default="anonimo")
    query: str = Field(..., min_length=1)
    metadata: Optional[Dict[str, Any]] = None


class ChatResponse(BaseModel):
    user_id: str
    response: str
    tokens: int = 0
    error: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class BotmakerSyncRequest(BaseModel):
    user_id: str
    query: str
    channel_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class BotmakerActionRequest(BaseModel):
    user_id: str
    action: str = "ping"
    payload: Optional[Dict[str, Any]] = None
