"""Construye el prompt final para el LLM a partir de la consulta y contexto."""
import logging

from state.schema import PipelineState

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Eres el asistente virtual de trámites vehiculares del Gobierno de Querétaro. "
    "Responde en español, de forma clara, breve y amable. "
    "No inventes requisitos, montos ni fundamentos legales; si no tienes información "
    "suficiente, indícalo y sugiere consultar los canales oficiales."
)


async def context_builder_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    query = state.get("query_original", "")
    messages = state.get("messages") or []
    contexts = state.get("qdrant_contexts") or []

    parts = [SYSTEM_PROMPT]

    if contexts:
        parts.append("\nContexto documental:")
        for ctx in contexts[:5]:
            if isinstance(ctx, dict):
                parts.append(f"- {ctx.get('text') or ctx.get('content') or ctx}")

    history = []
    for msg in messages[-6:]:
        if isinstance(msg, dict) and msg.get("content"):
            history.append(f"{msg.get('role', 'user')}: {msg.get('content')}")
    if history:
        parts.append("\nHistorial reciente:\n" + "\n".join(history))

    if state.get("api_results"):
        parts.append(f"\nDatos de API: {state['api_results']}")

    parts.append(f"\nConsulta del ciudadano: {query}\nRespuesta:")

    state["llm_prompt"] = "\n".join(parts)
    state["prompt_metadata"] = {
        "num_contexts": len(contexts),
        "num_history": len(history),
        "intent": state.get("intent"),
    }
    logger.info(
        f"[{state.get('correlation_id', 'unknown')}] prompt construido "
        f"({len(state['llm_prompt'])} chars)"
    )
    return state
