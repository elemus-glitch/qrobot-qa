import os
import time
import logging
from typing import Dict, Any, Optional, Tuple
import requests

logger = logging.getLogger(__name__)

# ==============================================================================
# CONFIGURACIÓN (variables de entorno)
# ==============================================================================

TOKEN_URL = os.getenv(
    "APPQRO_PASE_TOKEN_URL",
    "https://appqrovhi-dev.queretaro.gob.mx/vehicular/api/v1/appqro/auth/login"
)
GENERAR_PASE_URL = os.getenv(
    "APPQRO_GENERAR_PASE_URL",
    "https://appqrovhi-dev.queretaro.gob.mx/vehicular/api/v1/appqro/generarPase"
)
APPQRO_USERNAME = os.getenv("APPQRO_PASE_USER", "4p14ppq20")
APPQRO_PASSWORD = os.getenv("APPQRO_PASE_PASS", "ek*>#2mtXPD3~^>G")

# Valores fijos por defecto (modificables)
DEFAULT_REQUIERE_FACTURA = os.getenv("APPQRO_REQUIERE_FACTURA", "N")
DEFAULT_ID_USUARIO = os.getenv("APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
REQUEST_TIMEOUT = int(os.getenv("APPQRO_TIMEOUT", "15"))


# ==============================================================================
# CLIENTE DE API (AUTH + GENERAR PASE)
# ==============================================================================

class PaseCajaClient:
    def __init__(
        self,
        token_url: str = TOKEN_URL,
        generar_pase_url: str = GENERAR_PASE_URL,
        username: str = APPQRO_USERNAME,
        password: str = APPQRO_PASSWORD,
        requiere_factura: str = DEFAULT_REQUIERE_FACTURA,
        id_usuario: str = DEFAULT_ID_USUARIO,
        timeout: int = REQUEST_TIMEOUT,
    ):
        self.token_url = token_url
        self.generar_pase_url = generar_pase_url
        self.username = username
        self.password = password
        self.requiere_factura = requiere_factura
        self.id_usuario = id_usuario
        self.timeout = timeout

    def _obtener_token(self) -> Tuple[bool, str]:
        """Obtiene el Bearer token. Retorna (True, token) o (False, mensaje_error)."""
        payload = {
            "username": self.username,
            "password": self.password,
        }
        try:
            resp = requests.post(
                self.token_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
            data = resp.json()
        except Exception as e:
            logger.error(f"[PASE_CAJA] Error de conexión al obtener token: {e}")
            return False, "No se pudo conectar con el servicio de autenticación."

        if data.get("codigo") == 1 and isinstance(data.get("datos"), dict):
            token = data["datos"].get("token")
            if token:
                return True, token

        return False, data.get("mensaje", "Error al obtener el token de autenticación.")

    def generar_pase(
        self,
        placas: str,
        tres_tc: str,
        requiere_factura: Optional[str] = None,
        id_usuario: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Ejecuta login + generarPase.
        
        Returns:
            (True, url) si codigo == 1
            (False, mensaje) si hubo cualquier error
        """
        # 1. Obtener token
        ok_token, token_o_error = self._obtener_token()
        if not ok_token:
            return False, token_o_error

        # 2. Consumir generarPase con Bearer Token
        headers = {
            "Authorization": f"Bearer {token_o_error}",
            "Content-Type": "application/json",
        }
        payload = {
            "placas": str(placas).strip().upper(),
            "3tc": str(tres_tc).strip(),
            "requiere_factura": requiere_factura or self.requiere_factura,
            "id_usuario": id_usuario or self.id_usuario,
        }

        try:
            resp = requests.post(
                self.generar_pase_url,
                json=payload,
                headers=headers,
                timeout=self.timeout,
            )
            data = resp.json()
        except Exception as e:
            logger.error(f"[PASE_CAJA] Error de conexión en generarPase: {e}")
            return False, "No se pudo conectar con el servicio para generar el pase de caja."

        # 3. Evaluar respuesta
        if data.get("codigo") == 1 and isinstance(data.get("datos"), dict):
            url = data["datos"].get("url")
            if url:
                return True, url

        # Si codigo != 1 (ej. -1) o falta la URL, retorna solo el "mensaje"
        return False, data.get("mensaje", "No fue posible generar el pase de caja.")


# ==============================================================================
# NODO LANGGRAPH
# ==============================================================================

async def pase_caja_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Nodo LangGraph independiente para generar pase de caja.

    INPUTS en state:
      - placas: str (Requerido)
      - 3tc: str    (Requerido)

    OUTPUTS al state:
      - api_results: str | None -> Solo la URL si salió bien
      - api_error: str | None   -> Solo el "mensaje" de la API si hubo error
      - api_latency_ms: int
    """
    placas = state.get("placas")
    tres_tc = state.get("3tc")

    if not placas or not tres_tc:
        return {
            "api_results": None,
            "api_error": "Se requieren las placas y los 3 últimos dígitos de la tarjeta de circulación (3tc).",
            "api_latency_ms": 0,
        }

    start = time.time()
    client = PaseCajaClient()
    ok, resultado = client.generar_pase(placas=placas, tres_tc=tres_tc)
    latency_ms = int((time.time() - start) * 1000)

    return {
        "api_results": resultado if ok else None,
        "api_error": None if ok else resultado,
        "api_latency_ms": latency_ms,
    }


# ==============================================================================
# PRUEBA RÁPIDA LOCAL
# ==============================================================================
if __name__ == "__main__":
    cliente = PaseCajaClient()
    ok, salida = cliente.generar_pase(placas="ULM738G", tres_tc="099")
    print("Éxito:" if ok else "Error:", salida)