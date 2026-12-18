"""Cliente HTTP asíncrono para generar el pase de caja de AppQro VHI."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

import httpx

from config.settings import settings
from utils.pase_caja_extract import (
    is_valid_https_url,
    normalize_3tc,
    normalize_placa,
)

logger = logging.getLogger(__name__)


class PaseCajaError(Exception):
    """Error base de la integración de pase de caja."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "api_error",
        latency_ms: int = 0,
        http_status: Optional[int] = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.latency_ms = latency_ms
        self.http_status = http_status


class PaseCajaConfigError(PaseCajaError):
    pass


class PaseCajaTimeoutError(PaseCajaError):
    pass


class PaseCajaAuthError(PaseCajaError):
    pass


class PaseCajaValidationError(PaseCajaError):
    pass


@dataclass
class PaseCajaResult:
    url: str
    latency_ms: int
    api_codigo: Optional[int] = None
    request_id: Optional[str] = None


def _parse_json_dict(response: httpx.Response) -> Dict[str, Any]:
    try:
        data = response.json()
    except Exception as exc:
        raise PaseCajaError(
            "Respuesta no JSON del servicio de pase de caja",
            code="invalid_json",
            http_status=response.status_code,
        ) from exc
    if not isinstance(data, dict):
        raise PaseCajaError(
            "Respuesta con formato inválido del servicio de pase de caja",
            code="invalid_response",
            http_status=response.status_code,
        )
    return data


def _is_success_code(value: Any) -> bool:
    return value == 1 or str(value).strip() == "1"


def _safe_api_message(data: Dict[str, Any], default: str) -> str:
    message = data.get("mensaje")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return default


class PaseCajaClient:
    """Login usuario/password -> Bearer token -> generarPase."""

    def __init__(self, settings_obj=settings, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.settings = settings_obj
        self.transport = transport
        self.token_url = (getattr(settings_obj, "APPQRO_PASE_TOKEN_URL", "") or "").strip()
        self.generar_pase_url = (getattr(settings_obj, "APPQRO_GENERAR_PASE_URL", "") or "").strip()
        self.username = (getattr(settings_obj, "APPQRO_PASE_USER", "") or "").strip()
        self.password = (getattr(settings_obj, "APPQRO_PASE_PASS", "") or "").strip()
        self.id_usuario = (getattr(settings_obj, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS") or "").strip()
        self.read_timeout = float(getattr(settings_obj, "APPQRO_PASE_TIMEOUT", 15))
        self.connect_timeout = float(getattr(settings_obj, "APPQRO_PASE_CONNECT_TIMEOUT", 3.0))
        self._validate_config()

    def _validate_config(self) -> None:
        missing = [
            name
            for name, value in {
                "APPQRO_PASE_TOKEN_URL": self.token_url,
                "APPQRO_GENERAR_PASE_URL": self.generar_pase_url,
                "APPQRO_PASE_USER": self.username,
                "APPQRO_PASE_PASS": self.password,
            }.items()
            if not value
        ]
        if not self.id_usuario:
            missing.append("APPQRO_ID_USUARIO")
        if missing:
            raise PaseCajaConfigError(
                f"Configuración de pase de caja incompleta: {', '.join(missing)}",
                code="config_incompleta",
            )
        for name, url in (
            ("APPQRO_PASE_TOKEN_URL", self.token_url),
            ("APPQRO_GENERAR_PASE_URL", self.generar_pase_url),
        ):
            if not is_valid_https_url(url):
                raise PaseCajaConfigError(
                    f"{name} debe ser una URL https:// válida",
                    code="config_invalid_url",
                )

    def _timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect_timeout,
            read=self.read_timeout,
            write=self.read_timeout,
            pool=self.connect_timeout,
        )

    async def _obtener_token(self, client: httpx.AsyncClient, correlation_id: str) -> str:
        payload = {"username": self.username, "password": self.password}
        try:
            response = await client.post(
                self.token_url,
                json=payload,
                headers={"Content-Type": "application/json"},
            )
        except httpx.TimeoutException as exc:
            logger.warning("[PASE_CAJA] timeout login correlation_id=%s", correlation_id)
            raise PaseCajaTimeoutError(
                "Tiempo de espera agotado al autenticar el servicio de pase de caja",
                code="timeout_login",
            ) from exc
        except httpx.RequestError as exc:
            logger.warning(
                "[PASE_CAJA] error conexión login correlation_id=%s type=%s",
                correlation_id,
                type(exc).__name__,
            )
            raise PaseCajaError(
                "No se pudo conectar con el servicio de autenticación.",
                code="connection_error_login",
                http_status=None,
            ) from exc

        data = _parse_json_dict(response)
        if response.status_code >= 400:
            logger.warning(
                "[PASE_CAJA] login HTTP %s correlation_id=%s",
                response.status_code,
                correlation_id,
            )
            raise PaseCajaAuthError(
                _safe_api_message(data, "Error al obtener el token de autenticación."),
                code="auth_http_error",
                http_status=response.status_code,
            )
        if _is_success_code(data.get("codigo")) and isinstance(data.get("datos"), dict):
            token = data["datos"].get("token")
            if isinstance(token, str) and token.strip():
                return token.strip()
        raise PaseCajaAuthError(
            _safe_api_message(data, "Error al obtener el token de autenticación."),
            code="auth_failed",
            http_status=response.status_code,
        )

    async def generar_pase(
        self,
        placas: str,
        tres_tc: str,
        id_usuario: Optional[str] = None,
        correlation_id: str = "unknown",
    ) -> PaseCajaResult:
        start = time.monotonic()
        placas_norm = normalize_placa(placas)
        tc_norm = normalize_3tc(tres_tc)
        if not placas_norm or not tc_norm:
            raise PaseCajaValidationError(
                "Placas o 3tc con formato inválido.",
                code="validation_error",
            )
        id_usuario_final = (id_usuario or self.id_usuario).strip()
        if not id_usuario_final:
            raise PaseCajaValidationError(
                "id_usuario vacío.",
                code="validation_error",
            )

        try:
            async with httpx.AsyncClient(timeout=self._timeout(), transport=self.transport) as client:
                token = await self._obtener_token(client, correlation_id)
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                }
                payload = {
                    "placas": placas_norm,
                    "3tc": tc_norm,
                    "requiere_factura": "N",
                    "id_usuario": id_usuario_final,
                }
                try:
                    response = await client.post(
                        self.generar_pase_url,
                        json=payload,
                        headers=headers,
                    )
                except httpx.TimeoutException as exc:
                    latency = int((time.monotonic() - start) * 1000)
                    logger.warning(
                        "[PASE_CAJA] timeout generarPase correlation_id=%s latency_ms=%s",
                        correlation_id,
                        latency,
                    )
                    raise PaseCajaTimeoutError(
                        "Tiempo de espera agotado al generar el pase de caja",
                        code="timeout_generar_pase",
                        latency_ms=latency,
                    ) from exc
                except httpx.RequestError as exc:
                    latency = int((time.monotonic() - start) * 1000)
                    logger.warning(
                        "[PASE_CAJA] error conexión generarPase correlation_id=%s type=%s",
                        correlation_id,
                        type(exc).__name__,
                    )
                    raise PaseCajaError(
                        "No se pudo conectar con el servicio para generar el pase de caja.",
                        code="connection_error_generar_pase",
                        latency_ms=latency,
                    ) from exc

                data = _parse_json_dict(response)
                latency = int((time.monotonic() - start) * 1000)
                if response.status_code >= 400:
                    logger.warning(
                        "[PASE_CAJA] generarPase HTTP %s correlation_id=%s latency_ms=%s",
                        response.status_code,
                        correlation_id,
                        latency,
                    )
                    raise PaseCajaError(
                        _safe_api_message(data, "No fue posible generar el pase de caja."),
                        code="http_error_generar_pase",
                        latency_ms=latency,
                        http_status=response.status_code,
                    )
                if _is_success_code(data.get("codigo")) and isinstance(data.get("datos"), dict):
                    url = data["datos"].get("url")
                    if isinstance(url, str) and is_valid_https_url(url):
                        logger.info(
                            "[PASE_CAJA] pase generado correlation_id=%s latency_ms=%s",
                            correlation_id,
                            latency,
                        )
                        codigo_raw = data.get("codigo")
                        try:
                            codigo_int = int(codigo_raw)
                        except Exception:
                            codigo_int = None
                        return PaseCajaResult(
                            url=url.strip(),
                            latency_ms=latency,
                            api_codigo=codigo_int,
                            request_id=data.get("request_id") or data.get("id"),
                        )
                    if isinstance(url, str) and url.strip():
                        raise PaseCajaError(
                            "El servicio devolvió una URL de pago inválida.",
                            code="invalid_url",
                            latency_ms=latency,
                        )
                raise PaseCajaError(
                    _safe_api_message(data, "No fue posible generar el pase de caja."),
                    code="business_error",
                    latency_ms=latency,
                    http_status=response.status_code,
                )
        except PaseCajaError:
            raise
        except Exception as exc:
            latency = int((time.monotonic() - start) * 1000)
            logger.error(
                "[PASE_CAJA] error inesperado correlation_id=%s type=%s",
                correlation_id,
                type(exc).__name__,
            )
            raise PaseCajaError(
                "Error inesperado al generar el pase de caja.",
                code="unexpected_error",
                latency_ms=latency,
            ) from exc
