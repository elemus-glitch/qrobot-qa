"""Nodo analizador: clasifica la intención de la consulta.

Usa heurísticas locales deterministas para clasificar la consulta en
trivial / off_topic / consulta_api / tramite. Si GLiNER2 está disponible
se puede ampliar aquí la extracción de entidades sin romper el pipeline.
"""
import logging
import re
import unicodedata

from state.schema import PipelineState

logger = logging.getLogger(__name__)

_TRIVIAL_EXACT = {
    "hola", "holi", "buenas", "buenos dias", "buenas tardes", "buenas noches",
    "que tal", "gracias", "muchas gracias", "de nada", "adios", "hasta luego",
    "ok", "okay", "si", "no", "bye", "hello", "hi", "buen dia",
}

_CONSULTA_API_HINTS = (
    "mi placa", "mis placas", "mi adeudo", "mis adeudos", "mi vehiculo",
    "mi coche", "mi auto", "mi licencia", "mi tarjeta", "mi folio",
    "consultar mi", "verificar mi", "estado de mi",
)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower().strip())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _classify(query: str) -> str:
    norm = _normalize(query)
    if not norm:
        return "trivial"
    if norm in _TRIVIAL_EXACT:
        return "trivial"
    if len(norm.split()) <= 3 and any(norm.startswith(g) for g in ("hola", "buenas", "gracias", "adios")):
        return "trivial"
    if any(hint in norm for hint in _CONSULTA_API_HINTS):
        return "consulta_api"
    return "tramite"


async def unified_analyzer_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    query = state.get("query_original", "")
    intent = _classify(query)
    state["intent"] = intent
    state["entities"] = state.get("entities") or {}
    state["analysis"] = {"intent": intent, "query": query}
    state.setdefault("target_json", None)
    logger.info(f"[{state.get('correlation_id', 'unknown')}] intent={intent} query={query[:80]!r}")
    return state


def route_after_unified_analyzer(state: PipelineState) -> str:
    return state.get("intent") or "tramite"
