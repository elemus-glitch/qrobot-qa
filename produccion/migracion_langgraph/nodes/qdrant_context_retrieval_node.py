"""Recuperación de contextos para trámites.

En este servidor no hay servicio Qdrant desplegado ni directorio TRAMITES_DIR,
por lo que el nodo degrada de forma controlada a contexto vacío. Si en el
futuro se levanta Qdrant, aquí se realizaría la búsqueda vectorial.
"""
import logging

from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def qdrant_context_retrieval_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    contexts = state.get("qdrant_contexts") or []
    state["qdrant_contexts"] = contexts
    state["retrieval_scenario"] = "sin_contexto_vectorial" if not contexts else "qdrant"
    logger.info(
        f"[{state.get('correlation_id', 'unknown')}] "
        f"contextos recuperados={len(contexts)}"
    )
    return state
