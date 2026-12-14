"""Handlers rápidos para saludos y consultas fuera de tema."""
import logging

from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def trivial_handler(state: PipelineState) -> PipelineState:
    state = dict(state)
    response = (
        "¡Hola! Soy el asistente virtual de trámites vehiculares de Querétaro. "
        "Puedes preguntarme sobre tenencia, refrendo, licencias, placas, "
        "tarjeta de circulación, multas o verificaciones."
    )
    state["response_final"] = response
    state["tokens_generados"] = 0
    state["retrieval_scenario"] = "trivial"
    state["messages"] = list(state.get("messages") or []) + [
        {"role": "user", "content": state.get("query_original", "")},
        {"role": "assistant", "content": response},
    ]
    return state


async def off_topic_handler(state: PipelineState) -> PipelineState:
    state = dict(state)
    response = (
        "Solo puedo ayudarte con trámites y servicios vehiculares de Querétaro. "
        "¿Sobre qué trámite necesitas información?"
    )
    state["response_final"] = response
    state["tokens_generados"] = 0
    state["retrieval_scenario"] = "off_topic"
    state["messages"] = list(state.get("messages") or []) + [
        {"role": "user", "content": state.get("query_original", "")},
        {"role": "assistant", "content": response},
    ]
    return state
