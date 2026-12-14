"""Estado compartido del pipeline LangGraph."""
from typing import Any, Dict, List, Optional, TypedDict


class PipelineState(TypedDict, total=False):
    # Identificación y consulta
    user_id: str
    correlation_id: str
    query_original: str
    messages: List[Dict[str, str]]

    # Análisis (GLiNER2 / router)
    intent: Optional[str]
    target_json: Optional[str]
    entities: Dict[str, Any]
    analysis: Dict[str, Any]

    # Recuperación / APIs
    retrieval_scenario: Optional[str]
    qdrant_contexts: List[Dict[str, Any]]
    api_results: Any
    api_error: Optional[str]
    api_latency_ms: int

    # Generación
    llm_prompt: str
    prompt_metadata: Optional[Dict[str, Any]]
    response_final: str
    tokens_generados: int
    error: Optional[str]
