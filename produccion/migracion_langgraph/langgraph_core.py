"""
LangGraph Core - Pipeline RAG Completo

Arquitectura Intent-Driven Hybrid RAG:
session_loader -> unified_analyzer -> qdrant_retrieval -> context_builder -> generator
                         | (conditional)
                   trivial/off_topic handlers
"""
import logging
from langgraph.graph import StateGraph, END

from state.schema import PipelineState
from config.settings import settings
from utils.pase_caja_extract import mask_text_pii

    # Imports de nodos
from nodes import (
    session_loader_node,
    unified_analyzer_node,
    route_after_unified_analyzer,
    trivial_handler,
    off_topic_handler,
    qdrant_context_retrieval_node,
    api_query_node,  # <-- Nuevo nodo
    pase_caja_node,
    context_builder_node,
    generator_node
)

# Configurar logging
from logging.handlers import RotatingFileHandler

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        RotatingFileHandler(
            'logs/langgraph.log',
            maxBytes=10_000_000,  # 10MB
            backupCount=5
        ),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


# Variables globales para Singleton
_APP_INSTANCE = None  # Con checkpointer
_APP_STATELESS = None  # Sin checkpointer


def _build_graph() -> StateGraph:
    """
    Construye el grafo RAG con todos los nodos y edges.
    
    Reutilizable entre versiones con/sin checkpointer.
    
    Flujo:
    1. session_loader: Carga contexto de sesion
    2. unified_analyzer (GLiNER2): Extrae entities, intent, aspectos
    3. route: Decide si es trivial/off-topic/api o context retrieval
    4. api_query: Consulta APIs gubernamentales (si intent=consulta_api)
    5. qdrant_retrieval: Busca contextos relevantes (si intent=tramite)
    6. context_builder: Construye prompt optimizado
    7. generator: Genera respuesta final con LLM
    """
    graph = StateGraph(PipelineState)
    
    # ==================================================================
    # NODOS
    # ==================================================================
    
    graph.add_node("session_loader", session_loader_node)
    graph.add_node("unified_analyzer", unified_analyzer_node)
    graph.add_node("trivial_handler", trivial_handler)
    graph.add_node("off_topic_handler", off_topic_handler)
    graph.add_node("api_query", api_query_node)  # <-- Nuevo nodo
    graph.add_node("pase_caja", pase_caja_node)
    graph.add_node("qdrant_retrieval", qdrant_context_retrieval_node)
    graph.add_node("context_builder", context_builder_node)
    graph.add_node("generator", generator_node)
    
    # ==================================================================
    # EDGES
    # ==================================================================
    
    # Entry point
    graph.set_entry_point("session_loader")
    
    # Session -> Analyzer
    graph.add_edge("session_loader", "unified_analyzer")
    
    # Analyzer -> Conditional routing
    graph.add_conditional_edges(
        "unified_analyzer",
        route_after_unified_analyzer,
        {
            "trivial": "trivial_handler",
            "off_topic": "off_topic_handler",
            "tramite": "qdrant_retrieval",
            "consulta_api": "api_query",  # <-- Nueva ruta
            "pase_caja": "pase_caja",
        }
    )
    
    # Trivial/Off-topic -> END (no necesitan RAG)
    graph.add_edge("trivial_handler", END)
    graph.add_edge("off_topic_handler", END)
    graph.add_edge("pase_caja", END)
    
    # API Query -> Context Builder (para generar respuesta con datos)
    # Se une al flujo normal para que el generador redacte la respuesta final
    graph.add_edge("api_query", "context_builder")

    # Qdrant -> Context Builder
    graph.add_edge("qdrant_retrieval", "context_builder")
    
    # Context Builder -> Generator
    graph.add_edge("context_builder", "generator")
    
    # Generator -> END
    graph.add_edge("generator", END)
    
    return graph


async def get_application():
    """
    Pipeline RAG completo con checkpointer PostgreSQL (Singleton).
    """
    global _APP_INSTANCE
    
    if _APP_INSTANCE is None:
        logger.info("[GRAPH] Inicializando pipeline RAG completo")
        
        graph = _build_graph()
        
        # Checkpointer PostgreSQL
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool
        
        logger.info(f"[GRAPH] Conectando a PostgreSQL: {settings.DB_HOST}:{settings.DB_PORT}")
        
        pool = AsyncConnectionPool(
            conninfo=settings.postgres_conn_string,
            max_size=45,
            kwargs={"autocommit": True}
        )
        
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()
        
        logger.info("[GRAPH] Compilando grafo RAG completo...")
        _APP_INSTANCE = graph.compile(checkpointer=checkpointer)
        
        logger.info("[GRAPH] Pipeline RAG compilado exitosamente")
    
    return _APP_INSTANCE


def get_application_stateless():
    """
    Pipeline RAG completo SIN checkpointer (para testing).
    """
    global _APP_STATELESS
    
    if _APP_STATELESS is None:
        logger.info("[GRAPH] Compilando pipeline RAG STATELESS")
        
        graph = _build_graph()
        _APP_STATELESS = graph.compile(debug=False)
        
        logger.info("[GRAPH] Pipeline RAG STATELESS compilado")
    
    return _APP_STATELESS


async def run_pipeline(user_id: str, query: str) -> dict:
    """
    Ejecuta el pipeline RAG completo.
    
    Args:
        user_id: ID del usuario
        query: Query original
    
    Returns:
        dict con response, tokens, error
    """
    logger.info(f"[PIPELINE] user_id={user_id}, query='{mask_text_pii(query)[:50]}...'")
    
    app = await get_application()
    
    initial_state = {
        "user_id": user_id,
        "query_original": query,
        # RESET explícito: evitar contaminación del state entre queries
        # El checkpointer de PostgreSQL persiste TODO el state por thread_id,
        # así que debemos limpiar campos transitorios en cada invocación.
        "api_results": None,
        "api_error": None,
        "api_latency_ms": 0,
        "api_query_type": None,
        "intent": None,
        "categoria": None,
        "aspectos_interes": [],
        "extracted_entities": {},
        "target_json": None,
        "confidence": 0.0,
        "ambiguous": False,
        "candidate_tramites": [],
        "session_context": None,
        "tramite_anterior": None,
        "qdrant_contexts": [],
        "qdrant_metadata": None,
        "llm_prompt": "",
        "response_final": "",
        "tokens_generados": 0,
        "retrieval_scenario": None,
        "prompt_metadata": None,
        "error": None,
    }
    
    config = {"configurable": {"thread_id": user_id}}
    
    try:
        final_state = await app.ainvoke(initial_state, config=config)
        
        logger.info("[PIPELINE] Ejecucion exitosa")
        
        metadata = {
            "scenario": final_state.get("retrieval_scenario"),
            "intent": final_state.get("intent"),
            "target_json": final_state.get("target_json"),
            "num_contexts": len(final_state.get("qdrant_contexts", [])),
            "rag_backend": (final_state.get("qdrant_metadata") or {}).get("backend_used", settings.RAG_BACKEND),
            "retrieval": final_state.get("qdrant_metadata"),
        }
        if final_state.get("intent") == "pase_caja":
            metadata["pase_caja"] = {
                "status": final_state.get("pase_caja_status"),
                "url": final_state.get("pase_caja_url"),
                "error": final_state.get("pase_caja_error"),
            }
        return {
            "response": final_state.get("response_final", ""),
            "tokens": final_state.get("tokens_generados", 0),
            "error": final_state.get("error"),
            "metadata": metadata,
        }
        
    except Exception as e:
        error_msg = f"Error: {str(e)}"
        logger.error(f"[PIPELINE] {error_msg}", exc_info=True)
        
        return {
            "response": "Lo siento, ocurrio un error al procesar tu consulta.",
            "tokens": 0,
            "error": error_msg,
            "metadata": {}
        }


if __name__ == "__main__":
    import asyncio
    
    print("=" * 70)
    print("Test Pipeline RAG E2E")
    print("=" * 70)
    print()
    
    async def test():
        result = await run_pipeline(
            user_id="test_user_rag",
            query="cuanto cuesta dar de baja un vehiculo"
        )
        
        print(f"Response: {result['response']}")
        print(f"Tokens: {result['tokens']}")
        print(f"Metadata: {result['metadata']}")
        print(f"Error: {result['error']}")
    
    asyncio.run(test())
    print()
    print("=" * 70)