"""
State Schema para el Pipeline LangGraph - OPTIMIZADO TRACK 0.

FASE 1: Campos minimalistas para reducir overhead de serialización.
FASE 2+: Descomentar campos según se implementen.
"""
from typing import TypedDict, Optional, List, Literal, Dict


class PipelineState(TypedDict, total=False):
    """
    State compartido entre todos los nodos del pipeline.
    
    TRACK 0: Schema minimalista (5 campos activos vs 20+ originales).
    Reduce overhead de serialización en ~70%.
    """
    
    # === TRACING (TRACK 0) ===
    correlation_id: str  # Para rastrear requests end-to-end en logs
    
    # === INPUT INICIAL (FASE 1) ===
    user_id: str
    query_original: str
    
    # === GENERATION (FASE 1) ===
    response_final: str
    tokens_generados: int
    error: Optional[str]
    
    # === SESSION CONTEXT ===
    session_context: Optional[str]  # Contexto de sesión formateado para el router
    session_id: Optional[str]
    messages: Optional[List[dict]]  # Historial conversacional: [{"role": "user/assistant", "content": "..."}]
    tramite_anterior: Optional[str]
    modalidad_anterior: Optional[str]
    ultimo_aspecto: Optional[str]
    historial_queries: Optional[List[str]]
    
    # === FASE 0: Query Intent Filter ===
    intent: Optional[str]  # consulta_tramite, saludo_simple, despedida, etc.
    is_trivial: Optional[bool]
    
    # === FASE 1: Category Classifier ===
    categoria: Optional[str]  # trámite vehicular, trámite hacienda, consulta general
    categoria_confidence: Optional[float]
    
    # === FASE 2: Tramite + Entity Extractor ===
    tramite: Optional[str]  # Nombre del trámite específico
    tramite_confidence: Optional[float]
    tipo_consulta: Optional[str]  # costo, requisitos, ubicación, horarios, etc.
    extracted_entities: Optional[dict]  # Entidades extraídas por GLiNER2
    
    # === FASE 3: Normalized Data ===
    normalized_tramite: Optional[str]
    validated_entities: Optional[dict]  # Entidades validadas y normalizadas
    
    # === UNIFIED ANALYZER - OUTPUT ===
    needs_clarification: Optional[bool]
    clarification_question: Optional[str]
    
    # === CONTEXT BUILDER (RAG) ===
    contexto_json: Optional[dict]
    secciones_faltantes: Optional[List[str]]
    
    # === API HANDLER (AppQro API Query Node) ===
    api_query_type: Optional[Literal["info_completa", "recibos", "fotomultas", "adeudo_placa", "vehiculos"]]
    placas_filtro: Optional[List[str]]  # Filtrar solo ciertas placas en consultas
    api_results: Optional[dict]  # Resultados estructurados de la API
    api_error: Optional[str]  # Error específico de la API
    api_latency_ms: Optional[int]  # Latencia de la llamada API
    
    
    # === PASE DE CAJA (AppQro VHI - JWT/Bearer) ===
    pase_caja_status: Optional[Literal[
        "collecting", "confirming", "processing", "completed", "failed", "cancelled"
    ]]
    pase_caja_placas: Optional[str]
    pase_caja_tres_tc: Optional[str]
    pase_caja_id_usuario: Optional[str]
    pase_caja_missing: Optional[List[str]]
    pase_caja_confirmed: Optional[bool]
    pase_caja_url: Optional[str]
    pase_caja_error: Optional[str]
    pase_caja_request_id: Optional[str]
    pase_caja_updated_at: Optional[str]
    pase_caja_last_question: Optional[str]
    pending_action: Optional[str]
    
    # === QDRANT CONTEXT RETRIEVAL (REFACTORED) ===
    qdrant_contexts: Optional[List[Dict]]  # Contextos recuperados de Qdrant
    retrieval_scenario: Optional[str]  # escenario_1_directo, escenario_2_multitramite, escenario_3_global
    qdrant_metadata: Optional[Dict]  # Metadata de la búsqueda (filtros, latency, etc)
    aspectos_interes: Optional[List[str]]  # Aspectos detectados por GLiNER2
    target_json: Optional[str]  # Target JSON del trámite
    candidate_tramites: Optional[List[str]]  # Trámites candidatos (multi-tramite)
    ambiguous: Optional[bool]  # Si hay ambigüedad en el trámite
    confidence: Optional[float]  # Confianza del matching
    
    # === CONTEXT BUILDER (REFACTORED) ===
    llm_prompt: Optional[str]  # Prompt final para LLM (construido por context_builder)
    prompt_metadata: Optional[Dict]  # Metadata del prompt (sources_used, scenario, etc)
    
    # === METADATA ===
    # latencia_total: float

