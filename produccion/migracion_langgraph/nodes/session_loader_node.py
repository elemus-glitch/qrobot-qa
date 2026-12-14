"""Carga/limpia el estado de sesión al inicio de cada turno."""
import logging
import uuid

from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def session_loader_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    state.setdefault("user_id", "anonimo")
    state["correlation_id"] = state.get("correlation_id") or uuid.uuid4().hex[:8]

    messages = state.get("messages") or []
    if not isinstance(messages, list):
        messages = []
    state["messages"] = messages[-20:]

    state.setdefault("qdrant_contexts", [])
    state.setdefault("api_latency_ms", 0)
    state.setdefault("tokens_generados", 0)
    state["response_final"] = ""
    state["error"] = None
    return state
