"""
Session Loader Node - Carga historial de conversación desde PostgreSQL

FASE 2: Session Management
Responsabilidad: Cargar el historial de mensajes previos de la sesión actual
para que los nodos subsecuentes tengan contexto conversacional.
"""
import logging
from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def session_loader_node(state: PipelineState) -> PipelineState:
    """
    Carga el historial de conversación desde el estado persistido.
    
    En LangGraph con checkpointer, el estado se carga automáticamente
    desde PostgreSQL cuando se proporciona un thread_id (session_id).
    
    Este nodo simplemente:
    1. Verifica si ya existe un historial de mensajes
    2. Inicializa el campo messages si es la primera interacción
    3. Opcionalmente construye un resumen del contexto de sesión
    
    Args:
        state: Estado actual del pipeline
    
    Returns:
        Estado con messages inicializado y session_context actualizado
    """
    session_id = state.get("session_id", "unknown")
    user_id = state.get("user_id", "unknown")
    correlation_id = state.get("correlation_id", "unknown")
    
    logger.info(f"[{correlation_id}] Session Loader: user_id={user_id}, session_id={session_id}")
    
    # 1. Inicializar messages si no existe (primera interacción de la sesión)
    if "messages" not in state or state["messages"] is None:
        state["messages"] = []
        logger.info(f"[{correlation_id}] Nueva sesión iniciada. Historial vacío.")
    else:
        # Sesión existente con historial previo
        num_messages = len(state["messages"])
        logger.info(f"[{correlation_id}] Sesión existente cargada. {num_messages} mensajes en historial.")
    
    # 2. Construir resumen de contexto de sesión (opcional pero útil para classifier)
    if state["messages"]:
        # Analizar los mensajes previos para extraer contexto clave
        session_summary = _build_session_summary(state["messages"])
        state["session_context"] = session_summary
        logger.info(f"[{correlation_id}] Contexto de sesión construido: {session_summary[:100]}...")
    else:
        state["session_context"] = "Primera interacción del usuario."
    
    # 3. Extraer información útil del historial (tramite_anterior, etc.)
    # Esto será útil para el classifier_node
    if state["messages"]:
        state["tramite_anterior"] = _extract_previous_topic(state["messages"])
    
    return state


def _build_session_summary(messages: list) -> str:
    """
    Construye un resumen comprimido del contexto de sesión.
    
    Estrategia:
    - Contar turnos
    - Identificar si el usuario se presentó (nombre)
    - Identificar el tema principal de consulta
    
    Args:
        messages: Lista de mensajes [{role: str, content: str}]
    
    Returns:
        Resumen textual del contexto
    """
    num_turns = len([m for m in messages if m["role"] == "user"])
    
    # Buscar si el usuario mencionó su nombre
    user_name = None
    for msg in messages:
        if msg["role"] == "user" and "me llamo" in msg["content"].lower():
            # Extraer nombre simple (asumiendo formato "me llamo X")
            try:
                parts = msg["content"].lower().split("me llamo")
                if len(parts) > 1:
                    name_part = parts[1].strip().split()[0].strip(".,!?")
                    user_name = name_part.capitalize()
            except:
                pass
    
    # Construir resumen
    summary_parts = [f"Turno #{num_turns}"]
    if user_name:
        summary_parts.append(f"Usuario se presentó como '{user_name}'")
    
    # Identificar temas mencionados (keywords básicos)
    topics = []
    keywords = {
        "alta": "alta de vehículo",
        "baja": "baja de vehículo", 
        "reemplacamiento": "reemplacamiento",
        "cambio de propietario": "cambio de propietario",
        "tarjeta de circulación": "tarjeta de circulación",
        "placas": "placas",
        "verificación": "verificación vehicular"
    }
    
    all_user_messages = " ".join([m["content"].lower() for m in messages if m["role"] == "user"])
    for keyword, topic in keywords.items():
        if keyword in all_user_messages:
            topics.append(topic)
    
    if topics:
        summary_parts.append(f"Temas consultados: {', '.join(list(dict.fromkeys(topics))[:3])}")
    
    return ". ".join(summary_parts) + "."


def _extract_previous_topic(messages: list) -> str:
    """
    Extrae el último trámite mencionado en la conversación.
    
    Args:
        messages: Lista de mensajes
    
    Returns:
        Nombre del trámite o "ninguno"
    """
    # Invertir la lista para buscar desde el mensaje más reciente
    for msg in reversed(messages):
        if msg["role"] == "user":
            content = msg["content"].lower()
            if "alta" in content:
                return "alta_vehiculo"
            elif "baja" in content:
                return "baja_vehiculo"
            elif "reemplacamiento" in content or "placas" in content:
                return "reemplacamiento"
            elif "cambio de propietario" in content:
                return "cambio_propietario"
            elif "tarjeta de circulación" in content:
                return "tarjeta_circulacion"
    
    return "ninguno"
