"""Consulta a APIs gubernamentales (AppQro).

No se invoca en el flujo básico restaurado; deja el estado preparado para
integrar la consulta real cuando las credenciales de AppQro estén configuradas.
"""
import logging
import time

from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def api_query_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    t0 = time.perf_counter()
    state["api_results"] = None
    state["api_error"] = None
    state["api_latency_ms"] = int((time.perf_counter() - t0) * 1000)
    logger.info(f"[{state.get('correlation_id', 'unknown')}] api_query sin integración activa")
    return state
