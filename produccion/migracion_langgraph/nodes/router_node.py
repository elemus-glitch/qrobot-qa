"""
router_node.py - Sistema de Mapping Simple y Robusto

Filosofía:
- Legibilidad > Cleverness
- Una regla = Un trámite
- Scoring explícito y debuggeable
- Defensivo ante limitaciones GLiNER2
"""
import asyncio
import logging
import re
import time
import httpx
from datetime import datetime, timezone
from typing import Dict, Any, List, Set, Optional
from dataclasses import dataclass, field
from state.schema import PipelineState
from config.settings import settings
from utils.pase_caja_extract import (
    detect_pase_caja_intent,
    extract_pase_caja_data,
    mask_text_pii,
    normalize_text,
)

logger = logging.getLogger(__name__)

# ============================================================================
# CONFIGURACIÓN
# ============================================================================

THRESHOLD_SINGLE_LABEL = 0.5   # Clasificación de intención
THRESHOLD_ENTITIES = 0.3        # Extracción de entidades
CONFIDENCE_THRESHOLD = 0.7      # Mínimo para decidir sin ambigüedad
AMBIGUITY_GAP = 0.2             # Gap mínimo entre top-1 y top-2

# Regex precompilados para intenciones triviales (< 1 ms, sin LLM ni GLiNER2)
_SALUDO_REGEX = re.compile(
    r'^\s*(hola|holi|buenos?\s+d[ií]as?|buenas?\s+tardes?|buenas?\s+noches?|buenas|hey|qu[eé]\s+tal|saludos?|hi|hello)\s*[.!?]*\s*$',
    re.IGNORECASE,
)
_DESPEDIDA_REGEX = re.compile(
    r'^\s*(adi[oó]s|hasta\s+luego|nos\s+vemos|bye|chao)\s*[.!?]*\s*$',
    re.IGNORECASE,
)
_AGRADECIMIENTO_REGEX = re.compile(
    r'^\s*(gracias|muchas\s+gracias|mil\s+gracias|te\s+agradezco)\s*[.!?]*\s*$',
    re.IGNORECASE,
)
_CONFIRMACION_REGEX = re.compile(
    r'^\s*(ok|okay|s[ií]|no|entendido|perfecto|va|de\s+acuerdo)\s*[.!?]*\s*$',
    re.IGNORECASE,
)


def _detect_trivial_intent(query: str) -> Optional[str]:
    """Detecta saludos, despedidas, agradecimientos y confirmaciones en < 1 ms."""
    q = query.strip()
    if _SALUDO_REGEX.match(q):
        return "saludo"
    if _DESPEDIDA_REGEX.match(q):
        return "despedida"
    if _AGRADECIMIENTO_REGEX.match(q):
        return "agradecimiento"
    if _CONFIRMACION_REGEX.match(q):
        return "confirmacion"
    return None


def _classify_intent_oci_sync(query: str) -> str:
    """
    Mini-clasificador de respaldo (~400-580 ms) usando el mismo endpoint dedicado
    de OCI Generative AI Phoenix. Solo se invoca en ROUTER_MODE=fast_path_oci
    cuando las reglas deterministas no detectan ningún marcador vehicular.
    """
    import oci
    from nodes.generator_node import _get_oci_client, _load_oci_config

    cfg = _load_oci_config()
    client = _get_oci_client(cfg)
    m = oci.generative_ai_inference.models

    prompt = (
        "Responde ÚNICAMENTE con una palabra: tramite, saludo u off_topic. "
        "Si la consulta es sobre trámites, pagos, placas, multas, tenencia, refrendo, "
        "verificación, licencias, tarjeta de circulación, citas, AppQro o vehículos en Querétaro, "
        "responde tramite. Sin explicaciones.\n"
        f"Consulta: {query}\nRespuesta:"
    )

    endpoint_id = cfg.get("endpoint_id") or cfg.get("endpoint_ocid")
    model_id = cfg.get("model_id") or cfg.get("model_ocid")
    if endpoint_id:
        serving_mode = m.DedicatedServingMode(endpoint_id=endpoint_id)
    elif model_id:
        serving_mode = m.OnDemandServingMode(model_id=model_id)
    else:
        raise ValueError("No se encontró endpoint_id ni model_id para clasificar en OCI")

    compartment_id = cfg.get("compartment_id") or cfg.get("compartment_ocid")
    resp = client.chat(
        m.ChatDetails(
            compartment_id=compartment_id,
            serving_mode=serving_mode,
            chat_request=m.GenericChatRequest(
                api_format=m.BaseChatRequest.API_FORMAT_GENERIC,
                messages=[m.UserMessage(content=[m.TextContent(text=prompt)])],
                max_tokens=getattr(settings, "OCI_ROUTER_MAX_TOKENS", 15),
                temperature=0.0,
                is_stream=False,
            ),
        )
    )
    choices = resp.data.chat_response.choices
    raw = "".join(
        getattr(item, "text", "") for item in choices[0].message.content
    ).strip().lower()

    if "off_topic" in raw or "off-topic" in raw:
        return "off_topic"
    if "saludo" in raw:
        return "saludo"
    return "tramite"


# ============================================================================
# SCHEMA GLiNER2
# ============================================================================

def get_unified_schema() -> Dict[str, Any]:
    """Schema GLiNER2 con best practices aplicadas"""
    return {
        "classifications": [
            {
                "name": "intencion",
                "labels": {
                    "tramite": (
                        "Preguntas sobre trámites, servicios o procedimientos del gobierno como "
                        "costos, requisitos, ubicaciones, procedimientos, adeudos, multas, verificación"
                    ),
                    "saludo": "Saludos y despedidas",
                    "pase_caja": (
                        "Solicitudes para generar, sacar, obtener o pagar un pase de caja "
                        "vehicular. No debe usarse para preguntas informativas sobre el trámite."
                    ),
                    # "consulta_api": DESHABILITADO temporalmente
                    "off_topic": "Temas no relacionados"
                },
                "multi_label": False,
                "threshold": THRESHOLD_SINGLE_LABEL
            }
        ],
        "entities": {
            # Objetos vehiculares
            "placas_vehiculares": "Placas o matrículas vehiculares mencionadas",
            "licencia_conducir": "Licencias de conducir o permisos para manejar",
            "tarjeta_circulacion": "Tarjetas de circulación vehicular",
            
            # Acciones
            "accion_dar_alta": "Acciones de registrar o dar de alta vehículos",
            "accion_dar_baja": "Acciones de dar de baja o cancelar registro vehicular",
            "accion_cambiar_datos": "Modificar información de registro, cambio de titular o domicilio",
            "accion_reponer": "Reponer o duplicar documentos vehiculares perdidos",
            "accion_verificar": "Verificar vehículos o pasar verificación",
            "accion_pagar": "Pagar adeudos o trámites vehiculares",
            "accion_consultar": "Consultar o revisar información vehicular",
            "accion_agendar_cita": "Agendar o solicitar citas para trámites",
            
            # Modificadores
            "vehiculo_nuevo": "Vehículos nuevos sin uso previo, de agencia",
            "vehiculo_usado": "Vehículos de segunda mano, seminuevo, con uso previo",
            "modalidad_digital": "Trámites o documentos digitales o electrónicos",
            "cambio_propietario": "Transferencia de propiedad vehicular, compra-venta, herencia",
            
            # Trámites específicos
            "refrendo_tenencia": "Refrendo vehicular o pago de tenencia anual",
            "multa_infraccion": "Multas vehiculares o infracciones de tránsito",
            "baja_vehicular": "Trámites de baja vehicular o cancelación de registro",
            "comprobante_pago": "Comprobantes o recibos de pagos vehiculares",
            "app_qro": "Aplicación móvil AppQro para gestión de vehículos",
            
            # Programas
            "programa_bajate": "Programa gubernamental de chatarrización Bájate",
            "programa_regularizate": "Programa gubernamental Regularízate",
            
            # Pase de caja
            "tres_tc": "Últimos 3 dígitos de la tarjeta de circulación (3tc)",
            
            # Keywords de aspectos
            "kw_costo": "Cuánto cuesta, precio, tarifa, costo, valor, descuento",
            "kw_adeudo": "Cuánto debo, adeudo, saldo, deuda, recargo, multa, estatus de pago",
            "kw_requisitos": "Qué necesito, documentos, papeles, copias, requisitos, condiciones",
            "kw_ubicacion": "Dónde, en qué lugar, módulo, oficina, dirección, horario, teléfono",
            "kw_procedimiento": "Cómo hago, pasos, proceso, procedimiento, instrucciones",
            
            # Grupos vulnerables
            "grupo_vulnerable": "Adulto mayor, tercera edad, persona con discapacidad, jubilado, pensionado, inapam"
        }
    }


# ============================================================================
# REGLA DE TRÁMITE
# ============================================================================

@dataclass
class TramiteRule:
    """
    Regla declarativa para identificar trámites
    
    Filosofía: Simple, explícita, debuggeable
    """
    json_file: str
    must_have: Set[str]                    # Todas requeridas (AND)
    any_of: Set[str] = field(default_factory=set)  # Al menos una (OR)
    boost_if: Set[str] = field(default_factory=set)  # Incrementan confidence
    block_if: Set[str] = field(default_factory=set)  # Invalidan match
    
    def matches(self, entities: Set[str]) -> bool:
        """¿Esta regla aplica a estas entidades?"""
        # Bloqueadores tienen prioridad
        if self.block_if & entities:
            return False
        
        # Verificar must_have
        if self.must_have and not self.must_have.issubset(entities):
            return False
        
        # Verificar any_of (si existe)
        if self.any_of and not (self.any_of & entities):
            return False
        
        return True
    
    def confidence(self, entities: Set[str]) -> float:
        """Calcular confidence score [0-1]"""
        if not self.matches(entities):
            return 0.0
        
        # Base: 0.75 (ajustado de 0.7) para alcanzar 0.8+ con un boost
        score = 0.75
        
        # Bonus: +0.1 por cada boost_if presente (max +0.3)
        boost_count = len(self.boost_if & entities)
        score += min(boost_count * 0.1, 0.3)
        
        return min(score, 1.0)
    
    def explain(self, entities: Set[str]) -> Dict[str, Any]:
        """Explicar por qué matcheó (debugging)"""
        return {
            "must_have_met": list(self.must_have & entities),
            "any_of_met": list(self.any_of & entities) if self.any_of else None,
            "boosts_applied": list(self.boost_if & entities),
            "blocked_by": list(self.block_if & entities),
            "confidence": self.confidence(entities)
        }


# ============================================================================
# REGLAS DE MAPEO
# ============================================================================

TRAMITE_RULES = [
    # BAJA VEHICULAR (Incluye programa Bájate)
    TramiteRule(
        json_file="veh-baja.json",
        must_have=set(),
        any_of={"baja_vehicular", "accion_dar_baja", "programa_bajate"},
        boost_if={"placas_vehiculares", "vehiculo_usado", "kw_requisitos"},
        block_if={"accion_dar_alta"}
    ),
    
    # CAMBIO DE PROPIETARIO (Más flexible)
    TramiteRule(
        json_file="veh-cambio-propietario.json",
        must_have=set(),
        any_of={"cambio_propietario", "accion_cambiar_datos"},
        boost_if={"vehiculo_usado", "kw_requisitos", "kw_costo"},
        block_if={"accion_dar_alta", "accion_dar_baja"}
    ),
    
    # ALTA NUEVO (Más flexible)
    TramiteRule(
        json_file="veh-alta-nuevo.json",
        must_have=set(),
        any_of={"vehiculo_nuevo", "accion_dar_alta"},
        boost_if={"placas_vehiculares", "kw_costo", "kw_requisitos"},
        block_if={"vehiculo_usado", "baja_vehicular", "cambio_propietario", "programa_regularizate"}
    ),
    
    # ALTA USADO (Más flexible)
    TramiteRule(
        json_file="veh-alta-usado.json",
        must_have=set(),
        any_of={"vehiculo_usado", "accion_dar_alta"},
        boost_if={"placas_vehiculares", "kw_costo", "kw_requisitos"},
        block_if={"vehiculo_nuevo", "baja_vehicular", "cambio_propietario", "programa_regularizate"}
    ),
    
    # VERIFICACIÓN
    TramiteRule(
        json_file="veh-verificacion-vehicular.json",
        must_have={"accion_verificar"},
        boost_if={"placas_vehiculares", "kw_ubicacion"}
    ),
    
    # MULTAS
    TramiteRule(
        json_file="veh-multas-infracciones.json",
        must_have={"multa_infraccion"},
        boost_if={"accion_pagar", "accion_consultar", "placas_vehiculares"}
    ),
    
    # REFRENDO/TENENCIA (Incluye programa Regularízate)
    TramiteRule(
        json_file="veh-refrendo-tenencia.json",
        must_have=set(),
        any_of={"refrendo_tenencia", "programa_regularizate"},
        boost_if={"accion_pagar", "kw_costo"}
    ),
    
    # APP QRO (Incluye licencia y tarjeta digital)
    TramiteRule(
        json_file="veh-gestion-vehiculos-appqro.json",
        must_have=set(),
        any_of={"app_qro", "modalidad_digital"},
        boost_if={"licencia_conducir", "tarjeta_circulacion"}
    ),
    
    # REPOSICIÓN PLACAS (OR en lugar de AND)
    TramiteRule(
        json_file="veh-reposicion-placas.json",
        must_have=set(),
        any_of={"placas_vehiculares", "accion_reponer"},
        boost_if={"kw_requisitos", "kw_costo"}
    ),
    
    # CITAS
    TramiteRule(
        json_file="veh-citas-vehiculares.json",
        must_have={"accion_agendar_cita"}
    ),
]


# ============================================================================
# POST-PROCESAMIENTO
# ============================================================================

def post_process_entities(entities: Dict[str, str]) -> Dict[str, str]:
    """
    Validar formatos (especialmente placas)
    Defensivo ante ruido de GLiNER2
    """
    PLACA_PATTERNS = [
        r"[A-Z]{3}-?\d{2,3}-?[A-Z0-9]{1,2}",
        r"[A-Z0-9]{3,4}-?[A-Z0-9]{3,4}"
    ]
    
    validated = entities.copy()
    
    # Validar placas si existen
    if "placas_vehiculares" in validated:
        placa_text = validated["placas_vehiculares"]
        is_valid = any(
            re.search(pattern, placa_text, re.IGNORECASE)
            for pattern in PLACA_PATTERNS
        )
        if not is_valid:
            del validated["placas_vehiculares"]
            logger.debug(f"[POST_PROCESS] Placa inválida removida: {placa_text}")
    
    return validated


def enhance_with_regex_fallback(entities: Dict[str, str], query: str) -> Dict[str, str]:
    """
    Regex fallback para patrones específicos que GLiNER2 falla consistentemente
    Solo agrega si GLiNER2 no detectó
    """
    REGEX_PATTERNS = {
        r"\bb[aá]jate\b": "programa_bajate",
        r"\bregular[ií]zate\b": "programa_regularizate",
        r"\bapp\s*qro\b": "app_qro",
    }
    
    query_lower = query.lower()
    enhanced = entities.copy()
    
    for pattern, entity_name in REGEX_PATTERNS.items():
        if entity_name not in enhanced and re.search(pattern, query_lower):
            enhanced[entity_name] = "regex_fallback"
            logger.info(f"[REGEX_FALLBACK] Agregado: {entity_name}")
    
    return enhanced


def enhance_with_keywords(entities: Dict[str, str], query: str) -> Dict[str, str]:
    """
    Detectar keywords que GLiNER2 falla consistentemente.
    
    ARQUITECTURA:
    - FASE 1: Detección pura (pattern matching en texto)
    - FASE 2: Inferencia (desambiguación basada en combinaciones)
    
    Esto garantiza comportamiento predecible independiente del orden.
    """
    enhanced = entities.copy()
    query_lower = query.lower()
    
    # =========================================================================
    # FASE 1: DETECCIÓN PURA
    # Solo agregar entidades basándose en patrones de texto
    # NO modificar entidades existentes aquí
    # =========================================================================
    
    # Aspectos
    if "kw_requisitos" not in enhanced:
        if any(w in query_lower for w in [
            "requisitos", "qué necesito", "documentos", "papeles", "necesito"
        ]):
            enhanced["kw_requisitos"] = "requisitos_detected"
    
    if "kw_procedimiento" not in enhanced:
        if any(w in query_lower for w in [
            "cómo", "como", "pasos", "procedimiento", "proceso", "instrucciones"
        ]):
            enhanced["kw_procedimiento"] = "procedimiento_detected"
    
    if "kw_costo" not in enhanced:
        if any(w in query_lower for w in [
            "cuánto", "cuanto", "costo", "precio", "cuesta", "vale", "sale"
        ]):
            enhanced["kw_costo"] = "costo_detected"
    
    if "kw_ubicacion" not in enhanced:
        if any(w in query_lower for w in [
            "dónde", "donde", "ubicación", "ubicacion", "módulo", "centros de", "dirección"
        ]):
            enhanced["kw_ubicacion"] = "ubicacion_detected"
    
    # Acciones
    if "accion_verificar" not in enhanced:
        if any(w in query_lower for w in [
            "verificar", "verificacion", "verificación", "pasar verificación",
            "berificacion", "verificentros", "verifico",
            "anticontaminante", "emisiones",
            "no verifico", "no verificar",
        ]):
            enhanced["accion_verificar"] = "verificar_detected"
    
    if "accion_reponer" not in enhanced:
        if any(w in query_lower for w in [
            "reponer", "reposición", "reposicion",
            "perdí", "perdi", "perdio", "se me perdio",
            "robaron", "robo", "extravío", "extravio",
            "duplicado", "reemplazo",
            "rota", "danada", "dañada", "daño", "dano",
            "doblo", "no se lee", "desgaste", "ilegible",
        ]):
            enhanced["accion_reponer"] = "reponer_detected"
    
    if "accion_agendar_cita" not in enhanced:
        if any(w in query_lower for w in [
            "cita", "agendar", "agenda", "apartar", "reservar"
        ]):
            enhanced["accion_agendar_cita"] = "cita_detected"
    
    if "accion_dar_baja" not in enhanced:
        if any(w in query_lower for w in [
            "dar de baja", "doy de baja", "baja de", "vaja",
            "cancelar registro", "eliminar registro",
            "ya no quiero", "desregistrar", "no lo quiero",
            "ya no tener", "no quiero tener",
        ]):
            enhanced["accion_dar_baja"] = "baja_detected"

    if "accion_dar_alta" not in enhanced:
        if any(w in query_lower for w in [
            "dar de alta", "doy de alta", "alta de", "alta vehicular",
            "hacer el alta", "tramitar alta", "emplacar", "emplacamiento",
            "sacar placas", "registrar vehiculo", "registrar vehículo",
            "registrar carro", "registrar auto", "inscribir vehiculo",
            "inscribir vehículo", "primer registro",
        ]):
            enhanced["accion_dar_alta"] = "alta_detected"

    if "vehiculo_nuevo" not in enhanced:
        if any(w in query_lower for w in [
            "vehiculo nuevo", "vehículo nuevo", "auto nuevo", "carro nuevo",
            "coche nuevo", "moto nueva", "camioneta nueva", "de agencia",
            "en agencia", "0 km", "cero kilometros", "cero kilómetros",
        ]):
            enhanced["vehiculo_nuevo"] = "nuevo_detected"

    if "vehiculo_usado" not in enhanced:
        if any(w in query_lower for w in [
            "vehiculo usado", "vehículo usado", "auto usado", "carro usado",
            "coche usado", "moto usada", "camioneta usada", "seminuevo",
            "segunda mano", "foraneo", "foráneo", "de otro estado",
            "placas de otro estado",
        ]):
            enhanced["vehiculo_usado"] = "usado_detected"

    if "placas_vehiculares" not in enhanced:
        if any(w in query_lower for w in ["placas", "placa"]):
            enhanced["placas_vehiculares"] = "placas_detected"

    if "multa_infraccion" not in enhanced:
        if any(w in query_lower for w in [
            "multa", "multas", "infraccion", "infracción", "infracciones",
            "fotomulta", "fotomultas", "no infraccion", "no infracción",
        ]):
            enhanced["multa_infraccion"] = "multa_detected"
    
    # Trámites específicos
    if "refrendo_tenencia" not in enhanced:
        if any(w in query_lower for w in ["tenencia", "refrendo"]):
            enhanced["refrendo_tenencia"] = "refrendo_detected"
    
    if "comprobante_pago" not in enhanced:
        if any(w in query_lower for w in ["comprobante", "recibo"]):
            enhanced["comprobante_pago"] = "comprobante_detected"
    
    if "licencia_conducir" not in enhanced:
        if any(w in query_lower for w in ["licencia"]):
            enhanced["licencia_conducir"] = "licencia_detected"
    
    if "tarjeta_circulacion" not in enhanced:
        if any(w in query_lower for w in ["tarjeta de circulación", "tarjeta digital", "tarjeta"]):
            enhanced["tarjeta_circulacion"] = "tarjeta_detected"
    
    if "modalidad_digital" not in enhanced:
        if any(w in query_lower for w in [
            "digital", "app", "electrónico", "electronico", "descargar",
            "celular", "movil", "móvil", "telefono", "teléfono",
            "en linea", "en línea", "internet",
            "bajar", "instalar", "vincular", "desvincular", "asociar", "desasociar",
            "enlazar", "agregar", "borrar" # Acciones app
        ]):
            enhanced["modalidad_digital"] = "digital_detected"
    
    # SINÓNIMOS - Términos coloquiales y de nicho
    if "cambio_propietario" not in enhanced:
        if any(w in query_lower for w in [
            "cambio de propietario", "cambiar propietario", "cambiar de propietario",
            "cambio propietario", "transferencia", "transferir", "cambiar titular",
            "endoso", "endosar", "traspaso", "traspasar",
            "heredé", "herencia",
            "a mi nombre", "poner a nombre", "ponerlo a mi nombre",
            "pasarlo a mi", "pasarlo al mio",
            "nombre del dueno", "nombre del dueño",
            "cambiar nombre", "cambiar el nombre",
            "ya no este a mi nombre",
        ]):
            enhanced["cambio_propietario"] = "sinonimo_detected"
    
    if "programa_bajate" not in enhanced:
        if any(w in query_lower for w in [
            "chatarrización", "chatarrizacion", "chatarizar", "chatarra",
            "desguace", "deshacerme", "retiro vehicular",
        ]):
            enhanced["programa_bajate"] = "sinonimo_detected"
    
    if "programa_regularizate" not in enhanced:
        if any(w in query_lower for w in [
            "pongo al corriente", "al corriente", "regularizar",
            "regularizar adeudos", "adeudos atrasados", "adeudo", "adeudos", # Adeudos genericos apuntan a regularizate/refrendo
            "recargos", "condonacion", "descuento", "multas viejas",
            "chocolate", "legalizar", "americano", "americanos",
            "extranjero", "nacionalizar", "estados unidos",
            "ponerse al dia", "ponerse al corriente"
        ]):
            enhanced["programa_regularizate"] = "sinonimo_detected"
    
    if "app_qro" not in enhanced:
        if any(w in query_lower for w in [
            "appqro", "la app", "en la app",
            "aplicacion del gobierno", "aplicación del gobierno",
            "en mi celular", "en mi telefono", "en el celular",
            "datos de mi carro en la app",
            "vehiculos en la app", "administro mis vehiculos",
        ]):
            enhanced["app_qro"] = "sinonimo_detected"
    
    if "multa_infraccion" not in enhanced:
        if any(w in query_lower for w in [
            "multa", "infracción", "infracciones",
            "fotomulta", "fotomultas"  # Sinónimo de nicho
        ]):
            enhanced["multa_infraccion"] = "multa_detected"

    
    # =========================================================================
    # FASE 1.5: FUZZY MATCHING (detección de typos)
    # Detectar palabras similares con errores ortográficos
    # Threshold: 85% similaridad (1-2 caracteres diferentes)
    # =========================================================================
    
    try:
        from rapidfuzz import fuzz
    except ImportError:
        from difflib import SequenceMatcher

        class _FallbackFuzz:
            @staticmethod
            def ratio(a: str, b: str) -> float:
                return SequenceMatcher(None, a, b).ratio() * 100.0

        fuzz = _FallbackFuzz()
    
    # Dividir query en palabras para analizar
    words = query_lower.split()
    
    # Reglas de fuzzy matching: {entidad: [palabras_objetivo]}
    fuzzy_rules = {
        "cambio_propietario": ["transferencia", "traspaso", "endoso"],
        "accion_verificar": ["verificar", "verificación"],
        "programa_bajate": ["chatarrización", "chatarra"],
        "refrendo_tenencia": ["tenencia", "refrendo"],
        "multa_infraccion": ["multa", "infracción"]
    }
    
    # Aplicar fuzzy matching solo si entidad NO fue detectada exactamente
    for entity_name, target_words in fuzzy_rules.items():
        if entity_name not in enhanced:
            for word in words:
                # Solo procesar palabras de 4+ caracteres (evitar falsos positivos)
                if len(word) < 4:
                    continue
                    
                for target in target_words:
                    similarity = fuzz.ratio(word, target)
                    if similarity >= 85:  # 85% similar (tolerancia 1-2 chars)
                        enhanced[entity_name] = f"fuzzy_{target}"
                        break
                
                # Si ya encontró match, salir
                if entity_name in enhanced:
                    break
    
    # =========================================================================
    # FASE 2: INFERENCIA / DESAMBIGUACIÓN
    # Modificar o priorizar entidades basándose en combinaciones
    # Esta fase se ejecuta DESPUÉS de toda la detección
    # =========================================================================
    
    # Desambiguación 1: Recibo de tenencia vs Pagar tenencia
    if "refrendo_tenencia" in enhanced and "comprobante_pago" in enhanced:
        # Si pide OBTENER/DESCARGAR recibo → Es comprobante, no pago
        recibo_keywords = ["descargar", "imprimir", "perdí", "perdi", "obtener", "reimprimir"]
        if any(w in query_lower for w in recibo_keywords):
            # Agregar flag de disambiguación para que regla de comprobantes tenga prioridad
            enhanced["_disambiguation_recibo"] = "true"
    
    return enhanced


# ============================================================================
# MAPPING SYSTEM
# ============================================================================

def detect_query_context(query: str, entities: Dict[str, str]) -> Dict[str, bool]:
    """
    Detectar contexto específico en la query para aplicar reglas de boost condicional
    
    Returns:
        Dict con flags de contexto detectado: {
            "multa": bool,
            "app_qro": bool,
            "regularizate": bool,
            "reposicion": bool
        }
    """
    query_lower = query.lower()
    context = {
        "multa": False,
        "app_qro": False,
        "regularizate": False,
        "reposicion": False
    }
    
    # Contexto Multa
    if "multa_infraccion" in entities:
        context["multa"] = True
    
    # Contexto App Qro
    if any(kw in query_lower for kw in ["app", "aplicación", "aplicacion", "celular", "móvil", "movil"]):
        context["app_qro"] = True
    if "app_qro" in entities or "modalidad_digital" in entities:
        context["app_qro"] = True
    
    # Contexto Regularízate
    if "programa_regularizate" in entities:
        if any(kw in query_lower for kw in ["descuento", "adeudo", "adeudos"]):
            context["regularizate"] = True
    
    # Contexto Reposición
    if "accion_reponer" in entities and "placas_vehiculares" in entities:
        context["reposicion"] = True
    
    return context


def map_entities_to_tramites(entities: Dict[str, str], query: str = "") -> Dict[str, Any]:
    """
    Sistema de scoring para identificar trámite con reglas de prioridad absoluta y boost condicional
    
    Arquitectura de decisión:
    1. PRIORIDAD ABSOLUTA: Entidades críticas fuerzan un trámite específico
    2. SCORING NORMAL: Calcular scores con reglas normales
    3. BOOST CONDICIONAL: Ajustar scores basado en contexto detectado
    4. DECISIÓN FINAL: Seleccionar top trámite con nueva scoring
    
    Returns:
        {
            "top_tramite": "veh-baja.json",
            "confidence": 0.87,
            "candidates": [...],
            "ambiguous": False,
            "reason": None
        }
    """
    entities_set = set(entities.keys())
    
    # =========================================================================
    # FASE 1: REGLAS DE PRIORIDAD ABSOLUTA
    # Estas entidades fuerzan un trámite específico con alta confidence
    # =========================================================================
    
    # Prioridad 1: Agendar cita siempre gana
    if "accion_agendar_cita" in entities_set:
        logger.info("[PRIORITY_RULE] accion_agendar_cita detectada → Forzando veh-citas-vehiculares.json")
        return {
            "top_tramite": "veh-citas-vehiculares.json",
            "confidence": 0.95,
            "candidates": [{
                "tramite": "veh-citas-vehiculares.json",
                "score": 0.95,
                "explanation": {"priority_rule": "accion_agendar_cita"}
            }],
            "ambiguous": False,
            "reason": "priority_rule_applied"
        }
    
    # Prioridad 2: Dar de baja en contexto App → Gestión AppQro (no baja fiscal)
    if "accion_dar_baja" in entities_set:
        if "app_qro" in entities_set or "modalidad_digital" in entities_set:
            logger.info("[PRIORITY_RULE] accion_dar_baja + app context → Forzando veh-gestion-vehiculos-appqro.json")
            return {
                "top_tramite": "veh-gestion-vehiculos-appqro.json",
                "confidence": 0.90,
                "candidates": [{
                    "tramite": "veh-gestion-vehiculos-appqro.json",
                    "score": 0.90,
                    "explanation": {"priority_rule": "dar_baja_app_context"}
                }],
                "ambiguous": False,
                "reason": "priority_rule_applied"
            }
    
    # =========================================================================
    # FASE 2: SCORING NORMAL
    # Calcular scores con todas las reglas normales
    # =========================================================================
    
    candidates = []
    for rule in TRAMITE_RULES:
        score = rule.confidence(entities_set)
        if score > 0:
            candidates.append({
                "tramite": rule.json_file,
                "score": score,
                "explanation": rule.explain(entities_set)
            })
    
    # Sin candidatos
    if not candidates:
        return {
            "top_tramite": None,
            "confidence": 0.0,
            "candidates": [],
            "ambiguous": True,
            "reason": "no_matching_rules"
        }
    
    # =========================================================================
    # FASE 3: BOOST CONDICIONAL
    # Ajustar scores basado en contexto detectado en query
    # =========================================================================
    
    if query:
        context = detect_query_context(query, entities)
        
        for candidate in candidates:
            tramite = candidate["tramite"]
            original_score = candidate["score"]
            
            # Contexto Multa: boost veh-multas-infracciones, penalizar otros
            if context["multa"]:
                if tramite == "veh-multas-infracciones.json":
                    candidate["score"] = min(original_score + 0.15, 1.0)
                    candidate["explanation"]["context_boost"] = "multa_context_+0.15"
                elif tramite not in ["veh-multas-infracciones.json", "veh-programa-regularizate.json"]:
                    # Penalizar trámites no relacionados con multas
                    candidate["score"] = max(original_score - 0.20, 0.0)
                    candidate["explanation"]["context_penalty"] = "multa_context_-0.20"
            
            # Contexto App Qro: boost gestion-appqro, penalizar trámites puramente físicos
            if context["app_qro"]:
                if tramite == "veh-gestion-vehiculos-appqro.json":
                    candidate["score"] = min(original_score + 0.15, 1.0)
                    candidate["explanation"]["context_boost"] = "app_context_+0.15"
                elif tramite in ["veh-verificacion-vehicular.json", "veh-citas-vehiculares.json"]:
                    # Penalizar trámites que no tienen versión digital
                    candidate["score"] = max(original_score - 0.25, 0.0)
                    candidate["explanation"]["context_penalty"] = "app_context_-0.25"
            
            # Contexto Regularízate: boost refrendo-tenencia
            if context["regularizate"]:
                if tramite == "veh-refrendo-tenencia.json":
                    candidate["score"] = min(original_score + 0.15, 1.0)
                    candidate["explanation"]["context_boost"] = "regularizate_context_+0.15"
            
            # Contexto Reposición: boost reposicion-placas
            if context["reposicion"]:
                if tramite == "veh-reposicion-placas.json":
                    candidate["score"] = min(original_score + 0.20, 1.0)
                    candidate["explanation"]["context_boost"] = "reposicion_context_+0.20"
    
    # =========================================================================
    # FASE 4: DECISIÓN FINAL
    # Re-ordenar por scores ajustados y seleccionar top
    # =========================================================================
    
    # Ordenar por score ajustado
    candidates.sort(key=lambda x: x["score"], reverse=True)
    
    top = candidates[0]
    second = candidates[1] if len(candidates) > 1 else None
    
    # Detectar ambigüedad
    ambiguous = False
    reason = None
    
    if top["score"] < CONFIDENCE_THRESHOLD:
        ambiguous = True
        reason = "low_confidence"
    elif second and (top["score"] - second["score"]) < AMBIGUITY_GAP:
        ambiguous = True
        reason = "multiple_candidates"
    
    return {
        "top_tramite": top["tramite"],
        "confidence": top["score"],
        "candidates": candidates[:3],  # Top 3
        "ambiguous": ambiguous,
        "reason": reason
    }


def map_entities_to_aspectos(entities: Dict[str, str]) -> List[str]:
    """Mapeo determinista de keywords a aspectos"""
    KEYWORD_MAP = {
        "kw_costo": "costo",
        "kw_adeudo": "adeudo",
        "kw_requisitos": "requisitos",
        "kw_ubicacion": "ubicacion",
        "kw_procedimiento": "procedimiento"
    }
    
    aspectos = {
        aspecto 
        for kw, aspecto in KEYWORD_MAP.items() 
        if kw in entities
    }
    
    return sorted(aspectos)


def get_categoria_from_entities(entities: Set[str]) -> str:
    """Detectar categoría por entidades presentes"""
    vehicular_markers = {
        # Objetos
        "placas_vehiculares", "licencia_conducir", "tarjeta_circulacion",
        
        # Trámites específicos
        "refrendo_tenencia", "multa_infraccion", "baja_vehicular",
        "comprobante_pago", "cambio_propietario",
        
        # Programas
        "programa_bajate", "programa_regularizate",
        
        # App
        "app_qro",
        
        # Estados de vehículo
        "vehiculo_nuevo", "vehiculo_usado",
        
        # Acciones
        "accion_verificar", "accion_dar_alta", "accion_dar_baja",
        "accion_reponer", "accion_pagar", "accion_consultar",
        "accion_agendar_cita", "accion_cambiar_datos",
        
        # Modalidad
        "modalidad_digital"
    }
    
    if entities & vehicular_markers:
        return "vehicular"
    
    return "incierto"


# ============================================================================
# PASE DE CAJA - HELPERS DE ESTADO
# ============================================================================

def _pase_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pase_flow_expired(updated_at: Optional[str]) -> bool:
    if not updated_at:
        return False
    try:
        dt = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - dt).total_seconds()
        ttl_raw = getattr(settings, "APPQRO_PASE_FLOW_TTL_SECONDS", 900)
        ttl = 900.0 if ttl_raw is None else float(ttl_raw)
        return elapsed > ttl
    except Exception:
        return False


def _clear_pase_caja_fields() -> Dict[str, Any]:
    return {
        "pase_caja_status": None,
        "pase_caja_placas": None,
        "pase_caja_tres_tc": None,
        "pase_caja_id_usuario": None,
        "pase_caja_missing": [],
        "pase_caja_confirmed": None,
        "pase_caja_url": None,
        "pase_caja_error": None,
        "pase_caja_request_id": None,
        "pase_caja_updated_at": None,
        "pase_caja_last_question": None,
        "pending_action": None,
    }


def _initial_pase_caja_result(query: str, data) -> Dict[str, Any]:
    return {
        "intent": "pase_caja",
        "categoria": "vehicular",
        "aspectos_interes": [],
        "extracted_entities": {"pase_caja": "solicitud_pase_caja"},
        "target_json": None,
        "confidence": 1.0,
        "ambiguous": False,
        "candidate_tramites": [],
        "pase_caja_status": "collecting",
        "pase_caja_placas": data.placas,
        "pase_caja_tres_tc": data.tres_tc,
        "pase_caja_id_usuario": str(getattr(settings, "APPQRO_ID_USUARIO", "") or ""),
        "pase_caja_missing": [],
        "pase_caja_confirmed": False,
        "pase_caja_url": None,
        "pase_caja_error": None,
        "pase_caja_request_id": None,
        "pase_caja_updated_at": _pase_now_iso(),
        "pase_caja_last_question": None,
        "pending_action": "pase_caja",
    }


def _looks_like_other_pase_query(query: str) -> bool:
    norm = normalize_text(query)
    if not norm:
        return False
    other_markers = (
        "tenencia", "licencia", "baja", "alta", "multa", "verificacion",
        "tarjeta de circulacion", "requisito", "cuanto cuesta", "donde",
        "como ", "que ",
    )
    if any(marker in norm for marker in other_markers):
        return True
    return len(norm.split()) >= 5 and ("?" in str(query) or norm.startswith("que "))


def _handle_pending_pase_caja(state: PipelineState, query: str) -> Optional[Dict[str, Any]]:
    status = state.get("pase_caja_status")
    if status not in ("collecting", "confirming"):
        return None

    expect_3tc = (
        status == "collecting"
        and bool(state.get("pase_caja_placas"))
        and not state.get("pase_caja_tres_tc")
    ) or state.get("pase_caja_last_question") == "3tc"
    data = extract_pase_caja_data(query, expect_3tc=expect_3tc)
    now = _pase_now_iso()

    if status == "confirming":
        # Primero procesar cambios de datos (p. ej. "cambia la placa a...").
        # Si hubo cambios, se vuelve a pedir confirmación sin llamar a la API.
        updates: Dict[str, Any] = {
            "intent": "pase_caja",
            "pase_caja_status": "confirming",
            "pase_caja_confirmed": False,
            "pase_caja_updated_at": now,
            "pending_action": "pase_caja",
        }
        changed = False
        if data.placas and not data.ambiguous_placas:
            updates["pase_caja_placas"] = data.placas
            changed = True
        if data.tres_tc:
            updates["pase_caja_tres_tc"] = data.tres_tc
            changed = True
        if changed:
            return updates

        if data.is_cancel or data.is_negative:
            return {
                "intent": "pase_caja",
                "pase_caja_status": "cancelled",
                "pase_caja_confirmed": False,
                "pase_caja_updated_at": now,
                "pending_action": "pase_caja",
            }
        if data.is_affirmative:
            return {
                "intent": "pase_caja",
                "pase_caja_status": "processing",
                "pase_caja_confirmed": True,
                "pase_caja_updated_at": now,
                "pending_action": "pase_caja",
            }
        if _looks_like_other_pase_query(query):
            return None
        return {
            "intent": "pase_caja",
            "pase_caja_status": "confirming",
            "pase_caja_confirmed": False,
            "pase_caja_updated_at": now,
            "pending_action": "pase_caja",
        }

    if data.is_cancel:
        return {
            "intent": "pase_caja",
            "pase_caja_status": "cancelled",
            "pase_caja_confirmed": False,
            "pase_caja_updated_at": now,
            "pending_action": "pase_caja",
        }

    # status == "collecting"
    updates = {
        "intent": "pase_caja",
        "pase_caja_status": "collecting",
        "pase_caja_confirmed": False,
        "pase_caja_updated_at": now,
        "pending_action": "pase_caja",
    }
    changed = False
    if data.placas and not data.ambiguous_placas:
        updates["pase_caja_placas"] = data.placas
        changed = True
    if data.tres_tc:
        updates["pase_caja_tres_tc"] = data.tres_tc
        changed = True
    if changed:
        return updates
    if _looks_like_other_pase_query(query):
        return None
    return {
        "intent": "pase_caja",
        "pase_caja_status": "collecting",
        "pase_caja_confirmed": False,
        "pase_caja_updated_at": now,
        "pending_action": "pase_caja",
    }


# ============================================================================
# NODO PRINCIPAL
# ============================================================================

async def unified_analyzer_node(state: PipelineState) -> Dict[str, Any]:
    """
    Análisis unificado con GLiNER2 + detectores deterministas (p. ej. pase de caja)
    
    Pipeline:
    1. Revisar flujo pendiente de pase de caja (sin llamar GLiNER2)
    2. Detectar solicitud directa de pase de caja por reglas
    3. Extraer con GLiNER2
    4. Post-procesar entidades
    5. Enhance con regex fallback
    6. Mapear a trámite
    7. Retornar resultado
    """
    logger.info("[UNIFIED_ANALYZER] Iniciando")
    
    # Obtener query
    query = state.get("query_original") or (
        state.get("messages", [{}])[-1].get("content", "") if state.get("messages") else ""
    )
    
    if not query:
        return {"intent": "off_topic", "categoria": "incierto", "error": "Query vacía"}

    pending_fields_clear: Dict[str, Any] = {}
    pending_status = state.get("pase_caja_status")
    if pending_status in ("collecting", "confirming"):
        if _pase_flow_expired(state.get("pase_caja_updated_at")):
            pending_status = None
            pending_fields_clear = _clear_pase_caja_fields()
        else:
            handled = _handle_pending_pase_caja(state, query)
            if handled is not None:
                logger.info(
                    "[UNIFIED_ANALYZER] Flujo pase de caja pendiente -> intent=pase_caja"
                )
                return handled
            # El usuario cambió de tema: limpiar flujo pendiente y analizar normal.
            pending_fields_clear = _clear_pase_caja_fields()
            pending_status = None
    elif state.get("pase_caja_status") is not None:
        # Limpiar estado residual de un flujo terminado/cancelado al iniciar otra consulta.
        pending_fields_clear = _clear_pase_caja_fields()

    # Solicitud directa de pase de caja (sin llamar a GLiNER2, es transaccional).
    if detect_pase_caja_intent(query):
        data = extract_pase_caja_data(query)
        logger.info("[UNIFIED_ANALYZER] Solicitud de pase de caja detectada por reglas")
        result = _initial_pase_caja_result(query, data)
        if pending_fields_clear:
            result.update(pending_fields_clear)
            # re-aplicar campos del flujo nuevo
            result.update(_initial_pase_caja_result(query, data))
        return result
    
    logger.info(f"[UNIFIED_ANALYZER] Query: '{mask_text_pii(query)[:100]}'")

    # 0) Fast-path para saludos/despedidas/agradecimientos/confirmaciones (< 1 ms)
    # Se evalúa ANTES de cualquier llamada a GLiNER2 u OCI.
    trivial_intent = _detect_trivial_intent(query)
    if trivial_intent is not None:
        logger.info(f"[UNIFIED_ANALYZER] Trivial detectado en fast-path: intent={trivial_intent}")
        result = {
            "intent": trivial_intent,
            "categoria": "incierto",
            "aspectos_interes": [],
            "extracted_entities": {},
            "target_json": None,
            "confidence": 1.0,
            "ambiguous": False,
            "candidate_tramites": [],
        }
        if pending_fields_clear:
            result.update(pending_fields_clear)
        return result

    router_mode = getattr(settings, "ROUTER_MODE", "fast_path_oci").lower()

    try:
        t_start = time.perf_counter()
        entities_map: Dict[str, str] = {}
        intencion = "tramite"
        intencion_conf = 0.0
        latency = 0.0

        # 1) Modo legado: llamar a GLiNER2 solo si ROUTER_MODE=gliner2
        if router_mode == "gliner2":
            schema = get_unified_schema()
            payload = {
                "text": query,
                "schema": schema,
                "threshold": THRESHOLD_ENTITIES,
                "include_confidence": True
            }

            async with httpx.AsyncClient(timeout=settings.GLINER2_TIMEOUT) as client:
                logger.info(f"[DEBUG_GLINER] Payload keys: {list(payload.keys())}")
                logger.info(f"[DEBUG_GLINER] Schema intents: {list(payload['schema']['classifications'][0]['labels'].keys())}")
                response = await client.post(
                    f"{settings.GLINER2_URL}/extract_combined",
                    json=payload
                )
                response.raise_for_status()

            result = response.json()
            latency = result.get("latency_ms", 0)
            api_result = result.get("result", {})

            logger.info(f"[DEBUG_GLINER] Raw API result: {api_result}")

            # Parsear intención
            intencion_data = api_result.get("intencion", {})
            intencion = intencion_data.get("label", "tramite")
            intencion_conf = intencion_data.get("confidence", 0.0)
            if intencion_conf < THRESHOLD_SINGLE_LABEL:
                intencion = "tramite"

            # Parsear entidades
            entidades_raw = api_result.get("entities", {})
            if isinstance(entidades_raw, dict):
                for entity_type, occurrences in entidades_raw.items():
                    if isinstance(occurrences, list) and occurrences:
                        if isinstance(occurrences[0], dict):
                            text = occurrences[0].get("text", "")
                            if text:
                                entities_map[entity_type] = text

        # 2) Post-procesamiento y capas deterministas (< 5 ms)
        entities_map = post_process_entities(entities_map)
        entities_map = enhance_with_regex_fallback(entities_map, query)
        entities_map = enhance_with_keywords(entities_map, query)

        # =========================================================================
        # SANITIZACION DE ENTIDADES (Corrección Lógica)
        # =========================================================================
        # 1. Si estamos hablando de la App, "baja" suele significar "desinstalar" o "borrar vehículo" (no baja fiscal)
        #    Solo mantenemos baja_vehicular si se menciona explícitamente "placas" o "padrón"
        if "app_qro" in entities_map and "accion_dar_baja" in entities_map:
            if not any(w in query.lower() for w in ["placas", "placa", "padron", "padrón", "fiscal"]):
                del entities_map["accion_dar_baja"]
                entities_map["modalidad_digital"] = "implied_by_context"

        # =========================================================================
        # Mapear aspectos y categoría
        aspectos = map_entities_to_aspectos(entities_map)
        categoria = get_categoria_from_entities(set(entities_map.keys()))

        # Determinar intención final según modo
        if categoria == "vehicular" or entities_map:
            intencion = "tramite"
            intencion_conf = max(intencion_conf, 0.95)
        elif router_mode == "fast_path_oci":
            # Sin marcadores vehiculares -> mini-clasificación OCI (~400-580 ms) para filtrar off_topic
            try:
                t_oci = time.perf_counter()
                intencion = await asyncio.to_thread(_classify_intent_oci_sync, query)
                intencion_conf = 0.9
                latency = (time.perf_counter() - t_oci) * 1000
                logger.info(
                    f"[UNIFIED_ANALYZER] Mini-clasificación OCI: intent={intencion} ({latency:.0f}ms)"
                )
            except Exception as oci_err:
                logger.warning(
                    f"[UNIFIED_ANALYZER] Mini-clasificación OCI falló, degradando a tramite: {oci_err}"
                )
                intencion = "tramite"
                intencion_conf = 0.5
        elif router_mode == "fast_path":
            intencion = "tramite"
            intencion_conf = 0.5
            latency = (time.perf_counter() - t_start) * 1000
        elif intencion_conf < THRESHOLD_SINGLE_LABEL:
            intencion = "tramite"

        if router_mode != "gliner2" and latency == 0.0:
            latency = (time.perf_counter() - t_start) * 1000

        mapping_result = {"top_tramite": None, "confidence": 0.0, "ambiguous": True, "candidates": []}
        if categoria == "vehicular":
            mapping_result = map_entities_to_tramites(entities_map, query)
            target_json = mapping_result["top_tramite"]
            confidence = mapping_result["confidence"]
            ambiguous = mapping_result["ambiguous"]

            # Log detallado
            if mapping_result["candidates"]:
                top_explanation = mapping_result["candidates"][0]["explanation"]
                logger.info(
                    f"[MAPPING] {target_json} (conf={confidence:.2f})",
                    extra={"explanation": top_explanation, "entities": list(entities_map.keys())}
                )
        else:
            target_json = None
            confidence = 0.0
            ambiguous = True

        # Pase de caja: solo si hay solicitud real; una consulta informativa sigue a RAG.
        if intencion == "pase_caja":
            if detect_pase_caja_intent(query):
                logger.info("[UNIFIED_ANALYZER] Pase de caja detectado por clasificador")
                result = _initial_pase_caja_result(query, extract_pase_caja_data(query))
                if pending_fields_clear:
                    result.update(pending_fields_clear)
                    result.update(_initial_pase_caja_result(query, extract_pase_caja_data(query)))
                return result
            intencion = "tramite"

        logger.info(
            f"[UNIFIED_ANALYZER] Mode={router_mode}, Intent={intencion} ({intencion_conf:.2f}), "
            f"Categoria={categoria}, Target={target_json}, "
            f"Latency={latency:.0f}ms"
        )
        
        # Extraer candidate_tramites para escenario 2
        candidate_tramites = []
        if categoria == "vehicular" and mapping_result.get("candidates"):
            candidate_tramites = [c["tramite"] for c in mapping_result["candidates"]]
        
        result = {
            "intent": intencion,
            "categoria": categoria,
            "aspectos_interes": aspectos,
            "extracted_entities": entities_map,
            "target_json": target_json,
            "confidence": confidence if target_json else 0.0,
            "ambiguous": ambiguous,
            "candidate_tramites": candidate_tramites,
        }
        if pending_fields_clear:
            result.update(pending_fields_clear)
        return result
        
    except Exception as e:
        logger.error(f"[UNIFIED_ANALYZER] Error GLiNER2, usando fallback heurístico: {e}")
        entities_map = post_process_entities({})
        entities_map = enhance_with_regex_fallback(entities_map, query)
        entities_map = enhance_with_keywords(entities_map, query)
        aspectos = map_entities_to_aspectos(entities_map)
        categoria = get_categoria_from_entities(set(entities_map.keys()))
        mapping_result = {"top_tramite": None, "confidence": 0.0, "ambiguous": True, "candidates": []}
        if categoria == "vehicular":
            mapping_result = map_entities_to_tramites(entities_map, query)
        target_json = mapping_result["top_tramite"]
        result = {
            "intent": "tramite",
            "categoria": categoria,
            "aspectos_interes": aspectos,
            "extracted_entities": entities_map,
            "target_json": target_json,
            "confidence": mapping_result["confidence"] if target_json else 0.0,
            "ambiguous": mapping_result["ambiguous"],
            "candidate_tramites": [c["tramite"] for c in mapping_result.get("candidates", [])],
            "error": None,
        }
        if pending_fields_clear:
            result.update(pending_fields_clear)
        return result


def route_after_unified_analyzer(state: PipelineState) -> str:
    """Routing basado en resultados del análisis"""
    intent = state.get("intent", "tramite")
    target_json = state.get("target_json")
    ambiguous = state.get("ambiguous", False)
    
    # Filtros
    if intent == "pase_caja":
        return "pase_caja"
    if intent in ("saludo", "saludo_simple", "despedida", "agradecimiento", "confirmacion"):
        return "trivial"
    if intent == "off_topic":
        return "off_topic"
    if intent == "consulta_api":
        # TEMPORALMENTE DESHABILITADO: redirigir a retrieval para validar sistema sin API
        logger.info("[ROUTER] consulta_api redirigido a tramite (API deshabilitada temporalmente)")
        return "tramite"
    
    # Trámites (directo o ambiguo → retrieval maneja escenarios 2/3)
    return "tramite"