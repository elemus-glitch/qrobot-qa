"""
Context Builder Node - Prompt Engineering Orchestrator

Responsabilidad única: Construir prompts optimizados para el LLM

Fuentes soportadas (al menos 1 requerida):
1. Qdrant contexts (información canónica)
2. API results (datos dinámicos)
3. Conversational memory (historial)

Filosofía:
- Defensive: Funciona con cualquier combinación de fuentes
- Modular: Cada fuente genera su sección independiente
- Scenario-aware: Adapta formato según contexto
"""
import logging
from typing import Dict, Any, List, Optional
from state.schema import PipelineState

logger = logging.getLogger(__name__)


# ============================================================================
# SECCIÓN: QDRANT CONTEXTS (DATOS CANÓNICOS)
# ============================================================================

def _build_qdrant_section(
    contexts: List[Dict],
    scenario: str
) -> Optional[Dict[str, str]]:
    """Formatear contextos de retrieval (local, OCI Vector Store o bucket)."""
    if not contexts:
        return None

    def _text(c: Dict) -> str:
        return str(c.get("descripcion") or c.get("text") or c.get("content") or "").strip()

    def _nombre(c: Dict) -> str:
        return str(c.get("nombre_tramite") or c.get("source") or c.get("tramite_id") or "Documento")

    def _aspecto(c: Dict) -> str:
        return str(c.get("aspecto") or "completo")

    def _tid(c: Dict) -> str:
        return str(c.get("tramite_id") or c.get("source") or "documento")

    scenario_norm = str(scenario or "").lower()
    is_multi = ("multitramite" in scenario_norm) or ("_2_" in scenario_norm) or ("multi" in scenario_norm)
    is_global = ("global" in scenario_norm) or ("_3_" in scenario_norm) or ("fallback" in scenario_norm)

    max_chars = 6000
    try:
        from config.settings import settings as _settings
        max_chars = int(getattr(_settings, "RAG_MAX_CONTEXT_CHARS", 6000) or 6000)
    except Exception:
        pass
    per_chunk_limit = max(300, max_chars // max(1, min(len(contexts), 5)))

    if not is_multi and not is_global:
        content = "\n\n".join([
            f"**{_aspecto(c).upper()}:**\n{_text(c)[:per_chunk_limit]}"
            for c in contexts
        ])
        return {
            "type": "qdrant_direct",
            "title": "INFORMACIÓN OFICIAL",
            "content": content,
            "metadata": {
                "num_chunks": len(contexts),
                "tramite": _nombre(contexts[0]),
            }
        }

    if is_multi:
        by_tramite: Dict[str, List[Dict]] = {}
        for c in contexts:
            by_tramite.setdefault(_tid(c), []).append(c)
        sections = []
        for _tid_key, chunks in by_tramite.items():
            nombre = _nombre(chunks[0])
            section_lines = [f"**OPCIÓN: {nombre}**"]
            for chunk in chunks:
                desc_truncated = _text(chunk)[:150]
                section_lines.append(f"  - {_aspecto(chunk)}: {desc_truncated}...")
            sections.append("\n".join(section_lines))
        return {
            "type": "qdrant_multi",
            "title": "TRÁMITES POSIBLES",
            "content": "\n\n".join(sections)[:max_chars],
            "metadata": {
                "num_tramites": len(by_tramite),
                "num_chunks": len(contexts)
            }
        }

    # Global / fallback
    items = []
    for i, c in enumerate(contexts, 1):
        items.append(
            f"{i}. **{_nombre(c)}** ({_aspecto(c)}):\n"
            f"   {_text(c)[:max(200, per_chunk_limit)]}..."
        )
    return {
        "type": "qdrant_global",
        "title": "OPCIONES RELEVANTES",
        "content": "\n\n".join(items)[:max_chars],
        "metadata": {"num_options": len(contexts)}
    }


# ============================================================================
# SECCIÓN: API RESULTS (DATOS DINÁMICOS)
# ============================================================================

def _build_api_section(api_results: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """
    Formatear resultados de APIs externas
    
    Args:
        api_results: {
            "adeudos": {...},
            "multas": {...},
            "verificacion": {...}
        }
    
    Returns:
        {
            "type": "api_data",
            "title": "DATOS ACTUALIZADOS",
            "content": "...",
            "metadata": {...}
        }
    """
    if not api_results:
        return None
    
    sections = []
    sources_used = []
    
    # Adeudos vehiculares
    if "adeudos" in api_results:
        # Estructura: {placa: {pending, total, status}} o directa
        adeudos_data = api_results["adeudos"]
        
        # Si es un dict de placas (caso info_completa), iteramos
        if adeudos_data and isinstance(adeudos_data, dict):
            # Verificar si es estructura por placa o directa
            first_val = next(iter(adeudos_data.values())) if adeudos_data else None
            
            if isinstance(first_val, dict) and "total" in first_val:
                # Caso: {placa: {total: ...}}
                for placa, info in adeudos_data.items():
                    sections.append(
                        f"**ADEUDOS ({placa}):**\n"
                        f"Total: ${info.get('total', 0):,.2f} MXN\n"
                        f"Estatus: {info.get('status', 'N/A')}\n"
                        f"Periodos pendientes: {info.get('pending', 0)}"
                    )
            elif "total" in adeudos_data:
                # Caso directo: {total: ...}
                sections.append(
                    f"**ADEUDOS VEHICULARES:**\n"
                    f"Total: ${adeudos_data.get('total', 0):,.2f} MXN\n"
                    f"Estatus: {adeudos_data.get('status', 'N/A')}\n"
                    f"Periodos pendientes: {adeudos_data.get('pending', 0)}"
                )
            
            sources_used.append("adeudos")
    
    # Multas e infracciones
    if "multas" in api_results:
        multas = api_results["multas"]
        items = multas.get("items", [])
        if items:
            sections.append(
                f"**MULTAS E INFRACCIONES:**\n"
                f"Cantidad: {len(items)}\n"
                f"Total: ${multas.get('total', 0)} MXN"
            )
            sources_used.append("multas")
    
    # Verificación vehicular
    if "verificacion" in api_results:
        verif = api_results["verificacion"]
        if verif.get("estatus"):
            sections.append(
                f"**VERIFICACIÓN VEHICULAR:**\n"
                f"Estatus: {verif.get('estatus', 'N/A')}\n"
                f"Última verificación: {verif.get('ultima_fecha', 'N/A')}"
            )
            sources_used.append("verificacion")
    
    if not sections:
        return None
    
    return {
        "type": "api_data",
        "title": "DATOS ACTUALIZADOS",
        "content": "\n\n".join(sections),
        "metadata": {
            "sources": sources_used,
            "num_sources": len(sources_used)
        }
    }


# ============================================================================
# SECCIÓN: CONVERSATIONAL MEMORY (HISTORIAL)
# ============================================================================

def _build_memory_section(
    messages: List[Dict],
    max_exchanges: int = 3
) -> Optional[Dict[str, str]]:
    """
    Formatear historial conversacional relevante
    
    TEMPORALMENTE DESHABILITADO: El historial causa alucinaciones.
    El formato "Usuario:" y "Asistente:" confunde al modelo.
    
    TODO: Implementar chat template de Mistral en lugar de formateo manual.
    
    Args:
        messages: Lista de mensajes [{"role": "user|assistant", "content": "..."}]
        max_exchanges: Máximo número de intercambios a incluir
    
    Returns:
        None (deshabilitado)
    """
    # DESHABILITADO COMPLETAMENTE
    return None
    
    # CÓDIGO ORIGINAL (comentado para referencia futura):
    # if not messages or len(messages) <= 1:
    #     # Solo mensaje actual, no hay historial
    #     return None
    # 
    # # Tomar últimos N intercambios (2 mensajes por intercambio)
    # max_messages = max_exchanges * 2
    # recent = messages[-(max_messages + 1):-1]  # Excluir mensaje actual
    # 
    # if not recent:
    #     return None
    # 
    # history_lines = []
    # for msg in recent:
    #     role = "Usuario" if msg.get("role") == "user" else "Asistente"
    #     content = msg.get("content", "")
    #     # Truncar si es muy largo
    #     content_truncated = content[:150] + "..." if len(content) > 150 else content
    #     history_lines.append(f"{role}: {content_truncated}")
    # 
    # return {
    #     "type": "memory",
    #     "title": "CONTEXTO PREVIO",
    #     "content": "\n".join(history_lines),
    #     "metadata": {
    #         "num_messages": len(recent),
    #         "num_exchanges": len(recent) // 2
    #     }
    # }


# ============================================================================
# ENSAMBLAJE DE PROMPT FINAL
# ============================================================================

def _get_instructions(scenario: str, has_api: bool) -> str:
    """
    Generar instrucciones específicas según escenario
    
    Args:
        scenario: Escenario de retrieval
        has_api: Si hay datos de API disponibles
    
    Returns:
        Texto de instrucciones para el LLM
    """
    # Instrucciones críticas para formato limpio
    base_instructions = [
        "- Responde DIRECTAMENTE, sin prefijos como 'RESPONSE:' o 'Asistente:'",
        "- NO repitas el formato del contexto previo",
        "- Responde de manera concisa y clara en español",
        "- Usa SOLO la información proporcionada en las secciones anteriores"
    ]
    
    if scenario == "escenario_1_directo":
        base_instructions.extend([
            "- Sé específico y directo con el trámite identificado",
            "- Si falta información, menciona qué aspectos no están cubiertos"
        ])
        if has_api:
            base_instructions.append("- Prioriza los datos actualizados de las APIs sobre cualquier otra fuente")
    
    elif scenario == "escenario_2_multitramite":
        base_instructions.extend([
            "- Identifica cuál trámite es el más apropiado para la pregunta del usuario",
            "- Si varios trámites aplican, explica brevemente las diferencias",
            "- Recomienda el más adecuado basándote en el contexto de la pregunta"
        ])
    
    else:  # escenario_3_global
        base_instructions.extend([
            "- Identifica la opción más relevante para la pregunta",
            "- Si ninguna es perfecta, sugiere la más cercana y explica qué falta",
            "- Prioriza opciones con información más completa"
        ])
    
    # Instrucción final crítica
    base_instructions.append("- Tu respuesta debe empezar INMEDIATAMENTE con la información solicitada")
    
    return "\n".join(base_instructions)


def _assemble_prompt(
    query: str,
    sections: List[Dict[str, str]],
    scenario: str
) -> str:
    """
    Ensamblar prompt final usando formato Mistral [INST] que ya funcionaba
    
    Args:
        query: Query original del usuario
        sections: Lista de secciones construidas
        scenario: Escenario de retrieval
    
    Returns:
        Prompt completo estructurado en formato Mistral
    """
    # Construir CONTEXTO OFICIAL a partir de las secciones
    contexto_parts = []
    
    # Agregar secciones en orden de prioridad
    section_order = ["api_data", "qdrant_direct", "qdrant_multi", "qdrant_global", "memory"]
    sections_by_type = {s["type"]: s for s in sections}
    
    for section_type in section_order:
        if section_type in sections_by_type:
            section =sections_by_type[section_type]
            contexto_parts.append(f"{section['title']}:")
            contexto_parts.append(section["content"])
            contexto_parts.append("")
    
    # Si no hay contexto, usar mensaje genérico
    if not contexto_parts:
        contexto_oficial = "No hay información específica disponible sobre este tema en la base de datos oficial."
    else:
        contexto_oficial = "\n".join(contexto_parts)
    
    # Detectar si hay API data para agregar instrucción especial
    has_api = any(s["type"] == "api_data" for s in sections)
    regla_api = "- Prioriza las APIs con datos actualizados sobre el contexto RAG\n        " if has_api else ""
    
    # FORMATO MISTRAL QUE FUNCIONABA
    prompt = f"""<s>[INST]
    ### ROL E INSTRUCCIONES
    Eres el asistente oficial del Gobierno de Querétaro para trámites vehiculares.
    IMPORTANTE: Responde SIEMPRE en español de México.

    REGLAS:
    - RESPONDE EN ESPAÑOL directamente, SIN prefijos como 'RESPONSE:' o 'Asistente:'
    - Usa SOLO el CONTEXTO OFICIAL proporcionado abajo
    - {regla_api}    - Sé claro, conciso y directo (máximo 3 párrafos)
    - Si existen URLs en el contexto, muéstralas exactamente como aparecen
    - NO inventes información que no esté en el contexto

    ### CONTEXTO OFICIAL

    {contexto_oficial}

    ### PREGUNTA DEL USUARIO
    {query}

    [/INST]

    Respuesta en español: """
    
    return prompt


# ============================================================================
# NODO PRINCIPAL
# ============================================================================

async def context_builder_node(state: PipelineState) -> Dict[str, Any]:
    """
    Construir prompt optimizado para LLM combinando múltiples fuentes
    
    Fuentes opcionales (mínimo 1 requerida):
    - qdrant_contexts: Información canónica
    - api_results: Datos dinámicos de APIs
    - messages: Historial conversacional
    
    Input (desde state):
        - query_original: Query del usuario
        - qdrant_contexts: Lista de chunks (opcional)
        - retrieval_scenario: Tipo de escenario (opcional)
        - api_results: Dict de resultados API (opcional)
        - messages: Lista de mensajes (opcional)
    
    Output (actualiza state):
        - llm_prompt: Prompt estructurado final
        - prompt_metadata: Metadata sobre construcción del prompt
    """
    logger.info("[CONTEXT_BUILDER] Iniciando construcción de prompt")
    
    # Extraer inputs
    query = state.get("query_original", "")
    qdrant_contexts = state.get("qdrant_contexts", [])
    scenario = state.get("retrieval_scenario", "escenario_1_directo")
    api_results = state.get("api_results", {})
    messages = state.get("messages", [])
    
    # Validación: Al menos una fuente debe estar presente
    has_qdrant = bool(qdrant_contexts)
    has_api = bool(api_results)
    has_memory = len(messages) > 1
    
    
    # Si hubo error en API, se registra (el LLM manejará el error en el prompt)
    api_error = state.get("api_error")
    if api_error:
        logger.warning(f"[CONTEXT_BUILDER] Error en API: {api_error}")


    if not (has_qdrant or has_api or has_memory):
        logger.warning("[CONTEXT_BUILDER] No hay fuentes disponibles, usando fallback")
        fallback_prompt = f"""<s>[INST]
    ### ROL E INSTRUCCIONES
    Eres el asistente oficial del Gobierno de Quer\u00e9taro para tr\u00e1mites vehiculares.
    IMPORTANTE: Responde SIEMPRE en espa\u00f1ol de M\u00e9xico.

    REGLAS:
    - RESPONDE EN ESPA\u00d1OL directamente, SIN prefijos como 'RESPONSE:' o 'Asistente:'
    - No tienes informaci\u00f3n espec\u00edfica para esta pregunta
    - Si es un saludo, responde amablemente e indica que puedes ayudar con tr\u00e1mites vehiculares
    - Si es una pregunta, indica que no tienes informaci\u00f3n y sugiere reformular

    ### PREGUNTA DEL USUARIO
    {query}

    [/INST]

    Respuesta en espa\u00f1ol: """
        return {
            "llm_prompt": fallback_prompt,
            "prompt_metadata": {
                "sources_used": [],
                "fallback": True,
                "reason": "no_sources_available"
            }
        }
    
    # Construir secciones
    sections = []
    
    if has_qdrant:
        qdrant_section = _build_qdrant_section(qdrant_contexts, scenario)
        if qdrant_section:
            sections.append(qdrant_section)
            logger.info(f"[CONTEXT_BUILDER] Sección Qdrant: {qdrant_section['type']}")
    
    if has_api:
        api_section = _build_api_section(api_results)
        if api_section:
            sections.append(api_section)
            logger.info(f"[CONTEXT_BUILDER] Sección API: {api_section['metadata']['sources']}")
    
    if has_memory:
        memory_section = _build_memory_section(messages)
        if memory_section:
            sections.append(memory_section)
            logger.info(f"[CONTEXT_BUILDER] Sección Memory: {memory_section['metadata']['num_exchanges']} exchanges")
    
    # Validación post-construcción
    if not sections:
        logger.warning("[CONTEXT_BUILDER] Secciones vac\u00edas despu\u00e9s de construcci\u00f3n")
        empty_prompt = f"""<s>[INST]
    ### ROL E INSTRUCCIONES
    Eres el asistente oficial del Gobierno de Quer\u00e9taro para tr\u00e1mites vehiculares.
    IMPORTANTE: Responde SIEMPRE en espa\u00f1ol de M\u00e9xico.

    REGLAS:
    - RESPONDE EN ESPA\u00d1OL directamente, SIN prefijos como 'RESPONSE:' o 'Asistente:'
    - La informaci\u00f3n recuperada est\u00e1 vac\u00eda para esta consulta
    - Indica amablemente que no encontraste informaci\u00f3n espec\u00edfica
    - Sugiere reformular la pregunta o contactar atenci\u00f3n al ciudadano

    ### PREGUNTA DEL USUARIO
    {query}

    [/INST]

    Respuesta en espa\u00f1ol: """
        return {
            "llm_prompt": empty_prompt,
            "prompt_metadata": {
                "sources_used": [],
                "fallback": True,
                "reason": "empty_sections"
            }
        }
    
    # Ensamblar prompt final
    prompt = _assemble_prompt(query, sections, scenario)
    
    # Metadata para debugging
    metadata = {
        "sources_used": [s["type"] for s in sections],
        "scenario": scenario,
        "num_qdrant_contexts": len(qdrant_contexts),
        "has_api_data": has_api,
        "has_memory": has_memory,
        "prompt_length": len(prompt),
        "fallback": False
    }
    
    logger.info(
        f"[CONTEXT_BUILDER] Prompt construido: {len(sections)} secciones, "
        f"{len(prompt)} caracteres"
    )
    
    return {
        "llm_prompt": prompt,
        "prompt_metadata": metadata
    }
