"""
Handlers para Triviales y Off-Topic

Responsabilidad: Manejar queries que no requieren el pipeline completo.
- Triviales: saludos, despedidas, agradecimientos, confirmaciones
- Off-topic: queries fuera del dominio de trámites
"""
import logging
import random
from typing import Dict, Any
from state.schema import PipelineState

logger = logging.getLogger(__name__)


async def trivial_handler(state: PipelineState) -> Dict[str, Any]:
    """
    Maneja queries triviales con respuestas predefinidas.
    
    No requiere llamadas a LLM ni GLiNER2.
    
    Args:
        state: Estado actual del pipeline
        
    Returns:
        Estado con response_final
    """
    intent = state.get("intent", "otro")
    
    logger.info(f"[TRIVIAL_HANDLER] Manejando intent: {intent}")
    
    # Respuestas predefinidas por tipo de intent
    responses = {
        "saludo": [
            "Hola! En que tramite puedo ayudarte hoy?",
            "Buenos dias! Estoy aqui para asistirte con tus tramites vehiculares. Que necesitas?",
            "Hola! Tienes alguna duda sobre tramites vehiculares o de hacienda?"
        ],
        "saludo_simple": [
            "Hola! En que tramite puedo ayudarte hoy?",
            "Buenos dias! Estoy aqui para asistirte con tus tramites vehiculares. Que necesitas?",
            "Hola! Tienes alguna duda sobre tramites vehiculares o de hacienda?"
        ],
        "despedida": [
            "¡Hasta luego! Que tengas un excelente día.",
            "¡Adiós! Estoy aquí cuando me necesites.",
            "¡Nos vemos! No dudes en regresar si necesitas más ayuda."
        ],
        "agradecimiento": [
            "¡Con gusto! ¿Hay algo más en lo que pueda ayudarte?",
            "¡Para eso estoy! ¿Necesitas información sobre algún otro trámite?",
            "¡Encantado de ayudar! ¿Alguna otra duda?"
        ],
        "confirmacion": [
            "Perfecto. ¿Hay algo más que necesites?",
            "Entendido. ¿Puedo ayudarte con algo más?",
            "De acuerdo. Si tienes más preguntas, aquí estoy."
        ],
        "otro": [
            "¿En qué puedo ayudarte hoy?",
            "Estoy aquí para asistirte. ¿Qué necesitas?"
        ]
    }
    
    # Seleccionar respuesta aleatoria
    response_list = responses.get(intent, responses["otro"])
    response = random.choice(response_list)
    
    logger.info(f"[TRIVIAL_HANDLER] Respuesta: {response}")
    
    return {
        "response_final": response,
        "tokens_generados": 0  # No usamos LLM
    }


async def off_topic_handler(state: PipelineState) -> Dict[str, Any]:
    """
    Maneja queries fuera del dominio de trámites.
    
    Redirige cortésmente al usuario al dominio correcto.
    
    Args:
        state: Estado actual del pipeline
        
    Returns:
        Estado con response_final
    """
    logger.info("[OFF_TOPIC_HANDLER] Manejando query off-topic")
    
    # Respuestas para redirigir al dominio
    responses = [
        "Lo siento, solo puedo ayudarte con trámites vehiculares y de hacienda del Estado de Querétaro. ¿Tienes alguna pregunta sobre esos temas?",
        "Mi especialidad son los trámites del gobierno de Querétaro (vehículos, placas, licencias, predial, etc.). ¿En qué trámite puedo asistirte?",
        "Solo tengo información sobre trámites gubernamentales de Querétaro. ¿Necesitas ayuda con algún trámite vehicular o de hacienda?"
    ]
    
    response = random.choice(responses)
    
    logger.info(f"[OFF_TOPIC_HANDLER] Respuesta: {response}")
    
    return {
        "response_final": response,
        "tokens_generados": 0  # No usamos LLM
    }

