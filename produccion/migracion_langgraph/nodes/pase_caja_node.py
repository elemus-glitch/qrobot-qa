"""Nodo LangGraph para generar el pase de caja desde conversación natural."""
from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from config.settings import settings
from integrations.pase_caja_client import (
    PaseCajaAuthError,
    PaseCajaClient,
    PaseCajaConfigError,
    PaseCajaError,
    PaseCajaTimeoutError,
    PaseCajaValidationError,
)
from state.schema import PipelineState
from utils.pase_caja_extract import (
    is_valid_https_url,
    mask_3tc,
    mask_placa,
    mask_text_pii,
    normalize_3tc,
    normalize_placa,
)

logger = logging.getLogger(__name__)

# Caché de idempotencia en memoria: key -> (expires_at_monotonic, url, latency_ms)
_IDEMPOTENCY_CACHE: Dict[str, Tuple[float, str, int]] = {}
_IN_FLIGHT_KEYS: set = set()


def clear_idempotency_cache() -> None:
    """Helper para pruebas."""
    _IDEMPOTENCY_CACHE.clear()
    _IN_FLIGHT_KEYS.clear()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact_history_text(text: str) -> str:
    masked = mask_text_pii(text)
    # No guardar la URL personal de pago en el historial/checkpoint.
    return re.sub(r"https?://[^\s]+", "[enlace-de-pago]", masked)


def _append_messages(state: Dict[str, Any], response: str) -> List[Dict[str, str]]:
    messages = list(state.get("messages") or [])
    query = mask_text_pii(str(state.get("query_original") or "").strip())
    if query:
        messages.append({"role": "user", "content": query})
    messages.append({"role": "assistant", "content": _redact_history_text(response)})
    return messages


def _partial(state: Dict[str, Any], text: str, **fields: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "response_final": text,
        "tokens_generados": 0,
        "messages": _append_messages(state, text),
        "query_original": mask_text_pii(str(state.get("query_original") or "")),
    }
    payload.update(fields)
    return payload


def _clear_sensitive_fields() -> Dict[str, Any]:
    return {
        "pase_caja_placas": None,
        "pase_caja_tres_tc": None,
        "pase_caja_confirmed": None,
        "pase_caja_missing": [],
        "pase_caja_last_question": None,
        "pending_action": None,
        "extracted_entities": {},
    }


def _idempotency_key(
    user_id: str,
    placas: str,
    tres_tc: str,
    id_usuario: str,
) -> str:
    raw = "|".join([user_id or "", placas, tres_tc, id_usuario])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> Optional[Tuple[str, int]]:
    entry = _IDEMPOTENCY_CACHE.get(key)
    if not entry:
        return None
    expires_at, url, latency = entry
    if time.monotonic() >= expires_at:
        _IDEMPOTENCY_CACHE.pop(key, None)
        return None
    return url, latency


def _cache_put(key: str, url: str, latency_ms: int) -> None:
    ttl = max(0, int(getattr(settings, "APPQRO_PASE_IDEMPOTENCY_TTL", 300)))
    if ttl <= 0:
        return
    _IDEMPOTENCY_CACHE[key] = (time.monotonic() + ttl, url, latency_ms)


def _success_response(
    state: Dict[str, Any],
    *,
    url: str,
    placas: str,
    latency_ms: int,
    request_id: Optional[str],
    cached: bool = False,
) -> Dict[str, Any]:
    placa_mask = mask_placa(placas)
    text = (
        f"Listo, generé tu pase de caja para las placas {placa_mask}:\n\n"
        "Puedes pagarlo en este enlace:\n"
        f"{url}\n\n"
        "El enlace es personal; no lo compartas. Si necesitas otro pase, dime."
    )
    fields = _clear_sensitive_fields()
    fields.update({
        "pase_caja_status": "completed",
        "pase_caja_url": url,
        "pase_caja_error": None,
        "pase_caja_request_id": request_id,
        "pase_caja_updated_at": _now_iso(),
        "api_results": None,
        "api_error": None,
        "api_latency_ms": latency_ms,
        "cached": cached,
    })
    return _partial(state, text, **fields)


def _error_response(
    state: Dict[str, Any],
    *,
    message: str,
    code: str,
    latency_ms: int,
) -> Dict[str, Any]:
    fields = _clear_sensitive_fields()
    fields.update({
        "pase_caja_status": "failed",
        "pase_caja_url": None,
        "pase_caja_error": message,
        "pase_caja_updated_at": _now_iso(),
        "api_results": None,
        "api_error": message,
        "api_latency_ms": latency_ms,
    })
    logger.warning("[PASE_CAJA] respuesta error code=%s", code)
    return _partial(state, message, **fields)


async def pase_caja_node(state: PipelineState) -> Dict[str, Any]:
    """Gestiona recolección, confirmación, llamada API y respuesta directa."""
    state_dict: Dict[str, Any] = dict(state)
    status = state_dict.get("pase_caja_status") or "collecting"
    correlation_id = str(state_dict.get("correlation_id") or "unknown")

    if status == "cancelled":
        text = "Entendido, cancelé la generación de tu pase de caja. ¿En qué más puedo ayudarte?"
        fields = _clear_sensitive_fields()
        fields.update({
            "pase_caja_status": "cancelled",
            "pase_caja_url": None,
            "pase_caja_error": None,
            "pase_caja_updated_at": _now_iso(),
            "api_results": None,
            "api_error": None,
            "api_latency_ms": 0,
            "extracted_entities": {},
        })
        return _partial(state_dict, text, **fields)

    if not settings.PASE_CAJA_ENABLED:
        return _error_response(
            state_dict,
            message=(
                "La generación de pase de caja no está disponible por el momento. "
                "Intenta más tarde o comunícate a atención ciudadana."
            ),
            code="disabled",
            latency_ms=0,
        )

    placas = normalize_placa(state_dict.get("pase_caja_placas"))
    tres_tc = normalize_3tc(state_dict.get("pase_caja_tres_tc"))
    id_usuario = (
        str(state_dict.get("pase_caja_id_usuario") or getattr(settings, "APPQRO_ID_USUARIO", "") or "")
        .strip()
    )

    # 1) Recolectar datos faltantes (uno a la vez).
    if not placas or not tres_tc:
        missing: List[str] = []
        if not placas:
            missing.append("placas")
        if not tres_tc:
            missing.append("3tc")
        if "placas" in missing:
            if tres_tc:
                text = (
                    f"Tengo la terminación {mask_3tc(tres_tc)} de tu tarjeta de circulación, "
                    "pero me falta la placa. ¿Para qué placas quieres generar el pase de caja? "
                    "(ejemplo: ULM738G)"
                )
            else:
                text = "¿Para qué placas quieres generar el pase de caja? (ejemplo: ULM738G)"
            last_question = "placas"
        else:
            text = (
                f"Para generar el pase de caja de las placas {mask_placa(placas)}, "
                "necesito los últimos 3 dígitos de tu tarjeta de circulación (3tc, no la tarjeta completa)."
            )
            last_question = "3tc"
        return _partial(
            state_dict,
            text,
            pase_caja_status="collecting",
            pase_caja_placas=placas,
            pase_caja_tres_tc=tres_tc,
            pase_caja_id_usuario=id_usuario,
            pase_caja_missing=missing,
            pase_caja_confirmed=False,
            pase_caja_url=None,
            pase_caja_error=None,
            pase_caja_request_id=None,
            pase_caja_last_question=last_question,
            pase_caja_updated_at=_now_iso(),
            pending_action="pase_caja",
            api_results=None,
            api_error=None,
            api_latency_ms=0,
        )

    # 2) Confirmación explícita antes de generar.
    confirmed = status == "processing" and state_dict.get("pase_caja_confirmed") is True
    if not confirmed:
        text = (
            "Voy a generar tu pase de caja con estos datos:\n"
            f"- Placas: {mask_placa(placas)}\n"
            f"- Terminación de tarjeta de circulación: {mask_3tc(tres_tc)}\n\n"
            "¿Confirmas? Responde \"sí\" para generar o \"cancelar\"."
        )
        return _partial(
            state_dict,
            text,
            pase_caja_status="confirming",
            pase_caja_placas=placas,
            pase_caja_tres_tc=tres_tc,
            pase_caja_id_usuario=id_usuario,
            pase_caja_missing=[],
            pase_caja_confirmed=False,
            pase_caja_url=None,
            pase_caja_error=None,
            pase_caja_request_id=None,
            pase_caja_last_question="confirm",
            pase_caja_updated_at=_now_iso(),
            pending_action="pase_caja",
            api_results=None,
            api_error=None,
            api_latency_ms=0,
        )

    # 3) Idempotencia: evitar generar dos veces por doble clic/reintento.
    idem_key = _idempotency_key(
        str(state_dict.get("user_id") or ""),
        placas,
        tres_tc,
        id_usuario,
    )
    cached = _cache_get(idem_key)
    if cached:
        url, cached_latency = cached
        return _success_response(
            state_dict,
            url=url,
            placas=placas,
            latency_ms=cached_latency,
            request_id=idem_key,
            cached=True,
        )
    if idem_key in _IN_FLIGHT_KEYS:
        return _partial(
            state_dict,
            "Ya se está procesando tu pase de caja. Espera unos segundos y revisa la respuesta.",
            pase_caja_status="processing",
            pase_caja_placas=placas,
            pase_caja_tres_tc=tres_tc,
            pase_caja_id_usuario=id_usuario,
            pase_caja_confirmed=True,
            pase_caja_updated_at=_now_iso(),
            pending_action="pase_caja",
            tokens_generados=0,
        )

    # 4) Llamada API (solo con confirmación explícita y estado processing).
    start = time.monotonic()
    _IN_FLIGHT_KEYS.add(idem_key)
    try:
        client = PaseCajaClient()
        result = await client.generar_pase(
            placas=placas,
            tres_tc=tres_tc,
            id_usuario=id_usuario,
            correlation_id=correlation_id,
        )
    except PaseCajaConfigError as exc:
        logger.error(
            "[PASE_CAJA] configuración incompleta correlation_id=%s code=%s",
            correlation_id,
            exc.code,
        )
        return _error_response(
            state_dict,
            message=(
                "No pude generar tu pase de caja porque el servicio no está configurado "
                "correctamente. Intenta más tarde o comunícate a atención ciudadana."
            ),
            code=exc.code,
            latency_ms=exc.latency_ms,
        )
    except PaseCajaTimeoutError as exc:
        logger.warning(
            "[PASE_CAJA] timeout correlation_id=%s code=%s",
            correlation_id,
            exc.code,
        )
        return _error_response(
            state_dict,
            message="El servicio de pase de caja tardó demasiado en responder. Intenta de nuevo más tarde.",
            code=exc.code,
            latency_ms=exc.latency_ms,
        )
    except PaseCajaValidationError as exc:
        logger.warning(
            "[PASE_CAJA] validación correlation_id=%s code=%s",
            correlation_id,
            exc.code,
        )
        return _error_response(
            state_dict,
            message=(
                "Los datos proporcionados no son válidos. Verifica las placas y los "
                "últimos 3 dígitos de tu tarjeta de circulación."
            ),
            code=exc.code,
            latency_ms=exc.latency_ms,
        )
    except PaseCajaAuthError as exc:
        logger.warning(
            "[PASE_CAJA] autenticación fallida correlation_id=%s code=%s",
            correlation_id,
            exc.code,
        )
        return _error_response(
            state_dict,
            message=(
                "No fue posible autenticar el servicio de pase de caja en este momento. "
                "Intenta más tarde o comunícate a atención ciudadana."
            ),
            code=exc.code,
            latency_ms=exc.latency_ms,
        )
    except PaseCajaError as exc:
        logger.warning(
            "[PASE_CAJA] error API correlation_id=%s code=%s",
            correlation_id,
            exc.code,
        )
        return _error_response(
            state_dict,
            message=(
                "No fue posible generar tu pase de caja en este momento. "
                "Verifica los datos e intenta de nuevo más tarde."
            ),
            code=exc.code,
            latency_ms=exc.latency_ms,
        )
    except Exception as exc:  # pragma: no cover - defensivo
        latency = int((time.monotonic() - start) * 1000)
        logger.error(
            "[PASE_CAJA] error inesperado correlation_id=%s type=%s",
            correlation_id,
            type(exc).__name__,
        )
        return _error_response(
            state_dict,
            message=(
                "No fue posible generar tu pase de caja en este momento. "
                "Intenta de nuevo más tarde."
            ),
            code="unexpected_error",
            latency_ms=latency,
        )
    finally:
        _IN_FLIGHT_KEYS.discard(idem_key)

    if not is_valid_https_url(result.url):
        logger.error(
            "[PASE_CAJA] URL inválida correlation_id=%s",
            correlation_id,
        )
        return _error_response(
            state_dict,
            message="El servicio devolvió una respuesta inválida. Intenta más tarde.",
            code="invalid_url",
            latency_ms=result.latency_ms,
        )

    _cache_put(idem_key, result.url, result.latency_ms)
    return _success_response(
        state_dict,
        url=result.url,
        placas=placas,
        latency_ms=result.latency_ms,
        request_id=idem_key,
        cached=False,
    )
