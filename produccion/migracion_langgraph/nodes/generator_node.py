"""
Generator Node — Inferencia LLM vía OCI Generative AI (Phoenix, Instance Principal).

Lee automáticamente la configuración oficial del servidor en `/etc/qrobot/phoenix.json`
(mismo archivo utilizado por `/usr/local/bin/qrobot-phoenix`), permitiendo sobreescribir
cualquier parámetro mediante variables de entorno en `.env`.
"""
import asyncio
import json
import logging
import pathlib
import time
from typing import Any, Dict, Optional, Tuple

import oci

from state.schema import PipelineState
from config.settings import settings

logger = logging.getLogger(__name__)

# Singletons para reutilizar configuración y cliente/signer de Instance Principal
_OCI_CFG: Optional[Dict[str, Any]] = None
_OCI_CLIENT: Optional[oci.generative_ai_inference.GenerativeAiInferenceClient] = None


def _load_oci_config() -> Dict[str, Any]:
    """
    Carga la configuración desde `/etc/qrobot/phoenix.json` y aplica overrides de `.env`.
    """
    global _OCI_CFG
    if _OCI_CFG is not None:
        return _OCI_CFG

    cfg: Dict[str, Any] = {}
    config_path = pathlib.Path(settings.OCI_PHOENIX_CONFIG_PATH)

    if config_path.exists():
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        logger.info(f"[OCI] Configuración cargada desde {config_path}")
    else:
        logger.warning(f"[OCI] No se encontró {config_path}; se usarán variables de entorno.")

    # Overrides opcionales desde .env
    if settings.OCI_REGION:
        cfg["region"] = settings.OCI_REGION
    if settings.OCI_FQDN:
        cfg["fqdn"] = settings.OCI_FQDN
    if settings.OCI_COMPARTMENT_ID:
        cfg["compartment_id"] = settings.OCI_COMPARTMENT_ID
    if settings.OCI_ENDPOINT_ID:
        cfg["endpoint_id"] = settings.OCI_ENDPOINT_ID
    if settings.OCI_MODEL_ID:
        cfg["model_id"] = settings.OCI_MODEL_ID

    _OCI_CFG = cfg
    return _OCI_CFG


def _get_oci_client(cfg: Dict[str, Any]) -> oci.generative_ai_inference.GenerativeAiInferenceClient:
    """
    Inicializa el cliente de OCI Generative AI Inference con Instance Principal,
    replicando exactamente la conexión verificada de `/usr/local/bin/qrobot-phoenix`.
    """
    global _OCI_CLIENT
    if _OCI_CLIENT is None:
        fqdn = cfg["fqdn"]
        service_endpoint = fqdn if fqdn.startswith("https://") else f"https://{fqdn}"
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        _OCI_CLIENT = oci.generative_ai_inference.GenerativeAiInferenceClient(
            {"region": cfg["region"]},
            signer=signer,
            service_endpoint=service_endpoint,
            timeout=(10, 60),
            retry_strategy=oci.retry.NoneRetryStrategy(),
        )
        logger.info(f"[OCI] Cliente inicializado -> {service_endpoint} (region={cfg['region']})")
    return _OCI_CLIENT


def _call_oci_chat_sync(prompt: str) -> Tuple[str, int, str]:
    """
    Ejecuta la petición de chat contra OCI Generative AI (síncrona, corre en hilo aparte).
    Retorna: (texto_respuesta, tokens_generados, request_id)
    """
    cfg = _load_oci_config()
    client = _get_oci_client(cfg)
    m = oci.generative_ai_inference.models

    # Construir mensaje de usuario (mismo formato que /usr/local/bin/qrobot-phoenix)
    msgs = [m.UserMessage(content=[m.TextContent(text=prompt)])]

    # Soportar tanto Dedicated AI Cluster (endpoint_id) como On-Demand (model_id)
    endpoint_id = cfg.get("endpoint_id") or cfg.get("endpoint_ocid")
    model_id = cfg.get("model_id") or cfg.get("model_ocid")

    if endpoint_id:
        serving_mode = m.DedicatedServingMode(endpoint_id=endpoint_id)
    elif model_id:
        serving_mode = m.OnDemandServingMode(model_id=model_id)
    else:
        raise ValueError(
            "No se encontró 'endpoint_id' ni 'model_id' en /etc/qrobot/phoenix.json ni en .env"
        )

    compartment_id = cfg.get("compartment_id") or cfg.get("compartment_ocid")
    if not compartment_id:
        raise ValueError(
            "No se encontró 'compartment_id' en /etc/qrobot/phoenix.json ni en .env"
        )

    chat_request = m.GenericChatRequest(
        api_format=m.BaseChatRequest.API_FORMAT_GENERIC,
        messages=msgs,
        max_tokens=settings.OCI_MAX_TOKENS,
        temperature=settings.OCI_TEMPERATURE,
        is_stream=False,
    )

    chat_details = m.ChatDetails(
        compartment_id=compartment_id,
        serving_mode=serving_mode,
        chat_request=chat_request,
    )

    response = client.chat(chat_details)
    request_id = response.headers.get("opc-request-id", "unknown")

    choices = response.data.chat_response.choices
    content_items = choices[0].message.content
    text_response = "".join(
        getattr(item, "text", "") for item in content_items
    ).strip()

    usage = getattr(response.data.chat_response, "usage", None)
    tokens = getattr(usage, "completion_tokens", None) or len(text_response.split())

    return text_response, tokens, request_id


async def generator_node(state: PipelineState) -> PipelineState:
    correlation_id = state.get("correlation_id", "unknown")
    t_start = time.perf_counter()

    # Nota: messages ya fue inicializado por session_loader_node
    user_query = state["query_original"]
    state["messages"].append({"role": "user", "content": user_query})

    # Validación estricta: el prompt DEBE venir del context_builder
    if not state.get("llm_prompt"):
        error_msg = (
            "llm_prompt no fue generado por context_builder. "
            "Esto indica un bug upstream en el pipeline. "
            "El generator_node NO debe construir prompts manualmente."
        )
        logger.error(f"[{correlation_id}] {error_msg}")
        raise ValueError(error_msg)

    prompt = state["llm_prompt"]
    t_ready = time.perf_counter()
    prep_ms = (t_ready - t_start) * 1000

    try:
        logger.info(
            f"[{correlation_id}] Enviando request a OCI Generative AI (Phoenix)... "
            f"(Prep: {prep_ms:.2f}ms)"
        )

        # Ejecutar llamada síncrona del SDK de OCI en un hilo separado para no bloquear FastAPI
        text_response, tokens, request_id = await asyncio.to_thread(
            _call_oci_chat_sync, prompt
        )

        t_received = time.perf_counter()
        wait_ms = (t_received - t_ready) * 1000

        state["response_final"] = text_response
        state["tokens_generados"] = tokens
        state["messages"].append({"role": "assistant", "content": text_response})

        t_end = time.perf_counter()
        post_ms = (t_end - t_received) * 1000
        total_ms = (t_end - t_start) * 1000

        logger.info(
            f"[{correlation_id}] FIN OCI. Total: {total_ms:.0f}ms | "
            f"Python Prep: {prep_ms:.1f}ms | "
            f"OCI Wait: {wait_ms:.0f}ms | "
            f"Python Post: {post_ms:.1f}ms | "
            f"Tokens: {tokens} | ReqID: {request_id}"
        )

    except Exception as e:
        logger.error(f"[{correlation_id}] Error llamando a OCI Generative AI: {e}", exc_info=True)
        raise e

    return state
