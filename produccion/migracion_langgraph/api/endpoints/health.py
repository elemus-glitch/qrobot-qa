"""
Endpoint de health check.

Provee información sobre el estado del servicio.
"""
import logging
from fastapi import APIRouter

from api.models import HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check():
    """
    Health check endpoint.
    
    Verifica:
    - Si el grafo está compilado
    - Tipo de checkpointer
    - Estado general del servicio
    """
    # Importar aquí para evitar circular imports
    from langgraph_core import _APP_INSTANCE
    
    graph_compiled = _APP_INSTANCE is not None
    
    # Determinar tipo de checkpointer
    checkpointer_type = "None"
    if graph_compiled and hasattr(_APP_INSTANCE, "checkpointer"):
        checkpointer_type = type(_APP_INSTANCE.checkpointer).__name__
    
    # Determinar status
    status = "healthy" if graph_compiled else "unhealthy"
    
    return HealthResponse(
        status=status,
        graph_compiled=graph_compiled,
        checkpointer_type=checkpointer_type,
        version="1.0.0-FASE1"
    )