"""Lógica común de escenarios de retrieval (directo, multi-trámite, global)."""
from typing import Any, Dict, List, Optional

ASPECTO_MAP = {
    "requisitos": "requisitos_presencial",
    "pasos": "pasos_presencial",
    "procedimiento": "pasos_presencial",
    "precio": "costo",
    "donde": "ubicaciones",
    "ubicacion": "ubicaciones",
    "online": "modalidad_web",
    "app": "modalidad_app",
    "web": "modalidad_web",
}

MAX_CHUNKS_SCENARIO_1 = 3
MAX_CHUNKS_SCENARIO_2 = 9
MAX_CHUNKS_SCENARIO_3 = 5


def _stem(value: Optional[str]) -> str:
    if not value:
        return ""
    name = str(value).split("/")[-1].split("\\")[-1]
    if name.endswith(".json"):
        return name[:-5]
    return name


def map_aspectos(aspectos: Optional[List[str]]) -> List[str]:
    mapped = []
    for asp in aspectos or []:
        mapped.append(ASPECTO_MAP.get(asp, asp))
    return list(dict.fromkeys(mapped))


def determine_scenario(state: Dict[str, Any]) -> str:
    target = state.get("target_json")
    confidence = float(state.get("confidence") or 0.0)
    ambiguous = bool(state.get("ambiguous"))
    if target and confidence >= 0.75 and not ambiguous:
        return "direct"
    if ambiguous:
        return "multi"
    return "global"


def select_contexts(
    ranked: List[Dict[str, Any]],
    state: Dict[str, Any],
    *,
    max_direct: int = MAX_CHUNKS_SCENARIO_1,
    max_multi: int = MAX_CHUNKS_SCENARIO_2,
    max_global: int = MAX_CHUNKS_SCENARIO_3,
) -> tuple[List[Dict[str, Any]], str]:
    """Filtra/balancea resultados ya ordenados según el estado del router."""
    if not ranked:
        return [], "sin_contexto_vectorial"

    scenario = determine_scenario(state)
    target_stem = _stem(state.get("target_json"))

    if scenario == "direct":
        filtered = [c for c in ranked if _stem(c.get("tramite_id") or c.get("source")) == target_stem]
        if filtered:
            return filtered[:max_direct], "escenario_1_directo"
        scenario = "global"

    if scenario == "multi":
        candidates = state.get("candidate_tramites") or []
        if not candidates and state.get("target_json"):
            candidates = [state.get("target_json")]
        candidate_stems = {_stem(c) for c in candidates if c}
        filtered = [
            c for c in ranked
            if _stem(c.get("tramite_id") or c.get("source")) in candidate_stems
        ] if candidate_stems else []
        pool = filtered or ranked
        by_tramite: Dict[str, List[Dict[str, Any]]] = {}
        for ctx in pool:
            key = _stem(ctx.get("tramite_id") or ctx.get("source")) or "documento"
            bucket = by_tramite.setdefault(key, [])
            if len(bucket) < 3:
                bucket.append(ctx)
        balanced = [c for bucket in by_tramite.values() for c in bucket]
        balanced.sort(key=lambda c: float(c.get("score") or 0.0), reverse=True)
        if balanced:
            return balanced[:max_multi], "escenario_2_multitramite"

    return ranked[:max_global], "escenario_3_global"
