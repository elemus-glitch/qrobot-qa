# ==============================================================================
# api_query_node.py - Nodo LangGraph para consultas AppQro con Encriptación AES
# ==============================================================================
# Migrado desde: /data/ai-projects/uia_dev/backend_with_rhubarb/assistant/api_service.py
#
# Propósito:
# ----------
# Nodo de LangGraph que consume las APIs oficiales de AppQro (Gobierno de Querétaro)
# para consultar información vehicular (vehículos, adeudos, recibos, multas, etc.).
#
# Características:
# ----------------
# ✓ Encriptación AES-CBC campo a campo (user, password, parámetros)
# ✓ 13 endpoints individuales preservando la lógica original
# ✓ 3 orquestadores complejos con dependencias entre APIs
# ✓ Normalización de datos para consumo por LLM
# ✓ Integración con PipelineState de LangGraph
#
# Arquitectura:
# -------------
# 1. AESEncryptor: Maneja cifrado/descifrado simétrico
# 2. AppQroAPIClient: Cliente HTTP con métodos por endpoint
# 3. api_query_node(): Función principal del nodo LangGraph
#
# ==============================================================================

import requests
import base64
import logging
from typing import Dict, List, Optional, Any
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.backends import default_backend
from datetime import datetime

from state.schema import PipelineState
from config.settings import settings

logger = logging.getLogger(__name__)


# ==============================================================================
# SECCIÓN 1: INFRAESTRUCTURA DE ENCRIPTACIÓN AES
# ==============================================================================

class AESEncryptor:
    """
    Manejador de encriptación/desencriptación AES-CBC para AppQro.
    
    Protocolo:
    ----------
    - Modo: AES-CBC (bloque 128 bits) con padding PKCS7
    - Key e IV: fijos en hex, compartidos por convenio gubernamental
    - Flujo: Texto → Base64 → AES → Base64 (doble codificación)
    
    Uso:
    ----
    Los headers 'User' y 'Password' se encriptan completamente.
    El body JSON tiene cada campo (dataa, datab, etc.) encriptado individualmente.
    """
    
    def __init__(self):
        """Inicializa con credenciales de settings."""
        self.aes_key = bytes.fromhex(settings.APPQRO_AES_KEY)
        self.aes_iv = bytes.fromhex(settings.APPQRO_AES_IV)
    
    def _encriptar(self, texto: str) -> str:
        """
        Encripta texto plano: Texto → Base64 → AES → Base64
        
        Args:
            texto: String en claro (ej: "external_ia_user")
            
        Returns:
            String encriptado en Base64 (ej: "YWJjMTIz...")
        """
        try:
            # 1. Texto → Base64
            b64_texto = base64.b64encode(texto.encode('utf-8'))
            
            # 2. Padding PKCS7
            padder = padding.PKCS7(128).padder()
            padded = padder.update(b64_texto) + padder.finalize()
            
            # 3. Encriptar con AES-CBC
            cipher = Cipher(
                algorithms.AES(self.aes_key),
                modes.CBC(self.aes_iv),
                backend=default_backend()
            )
            encryptor = cipher.encryptor()
            encriptado = encryptor.update(padded) + encryptor.finalize()
            
            # 4. Resultado → Base64
            return base64.b64encode(encriptado).decode('utf-8')
        except Exception as e:
            logger.error(f"[AES] Error encriptando: {e}")
            raise

    def _desencriptar(self, texto_encriptado: str) -> str:
        """
        Desencripta texto: Base64 → AES → Base64 → Texto
        
        Args:
            texto_encriptado: String en Base64 cifrado
            
        Returns:
            String en claro
        """
        try:
            # 1. Base64 → bytes
            encriptado = base64.b64decode(texto_encriptado)
            
            # 2. Desencriptar con AES-CBC
            cipher = Cipher(
                algorithms.AES(self.aes_key),
                modes.CBC(self.aes_iv),
                backend=default_backend()
            )
            decryptor = cipher.decryptor()
            padded = decryptor.update(encriptado) + decryptor.finalize()
            
            # 3. Quitar padding
            unpadder = padding.PKCS7(128).unpadder()
            b64_texto = unpadder.update(padded) + unpadder.finalize()
            
            # 4. Base64 → Texto
            return base64.b64decode(b64_texto).decode('utf-8')
        except Exception as e:
            logger.error(f"[AES] Error desencriptando: {e}")
            raise

    def _desencriptar_dict(self, texto_encriptado: str) -> dict:
        """
        Helper para desencriptar y parsear JSON.
        
        Args:
            texto_encriptado: String cifrado que contiene JSON
            
        Returns:
            Dict parseado
        """
        import json
        desencriptado = self._desencriptar(texto_encriptado)
        return json.loads(desencriptado)


# ==============================================================================
# SECCIÓN 2: CLIENTE DE APIs APPQRO
# ==============================================================================

class AppQroAPIClient:
    """
    Cliente para consumir APIs REST de AppQro con encriptación campo a campo.
    
    Endpoints soportados (13):
    ---------------------------
    - /citizen-info: Información de ciudadano
    - /vehicles: Lista de vehículos del usuario
    - /info-vehicle: Detalle de un vehículo específico
    - /get-adeudo-tenencia: Adeudo de tenencia/refrendo
    - /get-adeudo/verifications: Adeudo de verificación vehicular
    - /get-policy/vehicle: Póliza de seguro vigente
    - /get-receipts/vehicle: Recibos de pago
    - /get-fotomultas: Fotomultas por vehículo
    
    Orquestadores complejos (3):
    -----------------------------
    - obtener_info_completa(): Vehículos + adeudos (tenencia + verificación)
    - obtener_recibos_ordenados(): Recibos clasificados por tipo
    - obtener_fotomultas_usuario(): Fotomultas de todas las placas
    """
    
    def __init__(self):
        """Inicializa cliente con headers encriptados."""
        self.base_url = settings.APPQRO_BASE_URL
        self.timeout = settings.APPQRO_TIMEOUT
        self.encryptor = AESEncryptor()
        
        # Headers con credenciales encriptadas
        self.headers = {
            'User': self.encryptor._encriptar(settings.APPQRO_USER),
            'Password': self.encryptor._encriptar(settings.APPQRO_PASSWORD),
            'Content-Type': 'application/json'
        }
        
    # ==========================================================================
    # HELPERS DE NORMALIZACIÓN (Conversión de tipos, limpieza de strings)
    # ==========================================================================
    
    def _to_int(self, v, default=None):
        """Convierte a int con fallback."""
        try:
            return int(str(v).strip())
        except Exception:
            return default if default is not None else v

    def _to_float(self, v, default=None):
        """Convierte a float con fallback."""
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return default if default is not None else v

    def _to_bool(self, v):
        """Convierte a bool desde string/int."""
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return bool(v)
        s = str(v).strip().lower()
        if s in ("true", "1", "si", "sí", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return v  # deja tal cual si es incierto

    def _clean_str(self, v):
        """Limpia strings: elimina dobles espacios y caracteres de control."""
        try:
            s = str(v).strip()
            return " ".join(s.split())
        except Exception:
            return v
    
    def _coerce_float(self, v, default=None):
        """Coerce a float con manejo de formato monetario."""
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return default if default is not None else v

    def _coerce_date(self, v):
        """Limpia fechas (conserva string)."""
        return self._clean_str(v)
    
    def _extract_key(self, url: str) -> str:
        """Extrae parámetro 'key' de una URL."""
        try:
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(url).query)
            k = qs.get("key", [""])[0]
            return k
        except Exception:
            return ""
    
    def _normalizar_fm_item(self, it: Dict, placa: str) -> Dict:
        """
        Normaliza un registro de fotomulta a esquema compacto para LLM.
        
        Campos esperados del backend:
        - dataa: Folio
        - datab: Monto
        - datac: Fecha infracción
        - datad: Fecha notificación
        - datae: Motivo
        - datag: Fecha vencimiento
        - datah: Hora
        - dataj: Evidencia en Base64
        """
        return {
            "pl": placa,
            "folio": self._clean_str(it.get("dataa") or it.get("folio") or ""),
            "monto": self._coerce_float(it.get("datab") or it.get("monto") or 0.0, 0.0),
            "fecha_infraccion": self._coerce_date(it.get("datac") or it.get("fecha_infraccion") or ""),
            "fecha_notificacion": self._coerce_date(it.get("datad") or it.get("fecha_notificacion") or ""),
            "motivo": self._clean_str(it.get("datae") or it.get("motivo") or ""),
            "vence": self._coerce_date(it.get("datag") or it.get("fecha_vencimiento") or ""),
            "hora": self._clean_str(it.get("datah") or it.get("hora") or ""),
            "evidencia_b64": it.get("dataj") or it.get("evidencia_b64") or ""
        }
    
    # ==========================================================================
    # APIs INDIVIDUALES (8 endpoints básicos)
    # ==========================================================================
    
    def obtener_info_usuario(self, email: str, telefono: str) -> Dict:
        """
        POST /citizen-info
        
        Args:
            email: Email del ciudadano
            telefono: Teléfono del ciudadano
            
        Returns:
            Dict con información del ciudadano
        """
        url = f"{self.base_url}/citizen-info"
        body = {
            "dataa": self.encryptor._encriptar(email),
            "datab": self.encryptor._encriptar(telefono)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        data = resp.json()
        
        # Desencriptar respuesta si viene encriptada
        if "dataa" in data and isinstance(data["dataa"], str):
            try:
                data["dataa"] = self.encryptor._desencriptar_dict(data["dataa"])
            except:
                pass  # Ya viene desencriptada
        
        return data
    
    def obtener_vehiculos(self, user_id: str) -> Dict:
        """
        POST /vehicles - Retorna lista de vehículos del usuario.
        
        CRÍTICO: Este endpoint es DEPENDENCIA de todos los orquestadores.
        Sin vehículos no hay placas para consultar adeudos/recibos/multas.
        
        Args:
            user_id: ID del usuario en AppQro
            
        Returns:
            Dict con estructura: {"dataa": [{"placa": "ABC123", "marca": "...", ...}]}
        """
        url = f"{self.base_url}/vehicles"
        body = {"dataa": self.encryptor._encriptar(user_id)}
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        data = resp.json()
        
        # Desencriptar respuesta
        if "dataa" in data and isinstance(data["dataa"], str):
            try:
                import json
                desencriptado = self.encryptor._desencriptar(data["dataa"])
                data["dataa"] = json.loads(desencriptado)
            except:
                pass
        
        return data
    
    def obtener_info_vehiculo(self, user_id: str, placa: str) -> Dict:
        """
        POST /info-vehicle - Detalle de un vehículo específico.
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict con información detallada del vehículo
        """
        url = f"{self.base_url}/info-vehicle"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        data = resp.json()
        
        if "dataa" in data and isinstance(data["dataa"], str):
            try:
                import json
                desencriptado = self.encryptor._desencriptar(data["dataa"])
                data["dataa"] = json.loads(desencriptado)
            except:
                pass
        
        return data
    
    def obtener_adeudo(self, user_id: str, placa: str) -> Dict:
        """
        POST /get-adeudo-tenencia - Adeudo de tenencia/refrendo.
        
        Normaliza campos:
        - dataa: pendiente/estatus
        - datab: placa
        - datac: adeudo_total
        - datad: status
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict normalizado con adeudo de tenencia
        """
        url = f"{self.base_url}/get-adeudo-tenencia"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        raw = resp.json()

        out: Dict = {}
        # dataa puede venir: (a) cifrada escalar; (b) en claro; (c) JSON en texto
        if "dataa" in raw:
            val = raw["dataa"]
            if isinstance(val, str):
                # 1º intento: descifrar
                try:
                    val_dec = self.encryptor._desencriptar(val)
                    # Si es JSON, parsear
                    try:
                        import json
                        maybe_obj = json.loads(val_dec)
                        out["dataa"] = maybe_obj
                    except Exception:
                        out["dataa"] = val_dec
                except Exception:
                    out["dataa"] = val
            else:
                out["dataa"] = val

        # Copiar resto de campos, intentando descifrar si son str
        for k in ("datab", "datac", "datad", "message", "datae"):
            if k in raw:
                v = raw[k]
                if isinstance(v, str):
                    try:
                        v = self.encryptor._desencriptar(v)
                    except Exception:
                        pass
                out[k] = v

        return out or raw

    def obtener_adeudos_verificacion(self, user_id: str, placa: str) -> Dict:
        """
        POST /get-adeudo/verifications - Adeudos de verificación vehicular.
        
        Estructura esperada:
        - dataa: mensaje legible
        - datab: booleano en string (vigente o no)
        - datac: lista de semestres/años faltantes
        - datad: lista de códigos
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict con estado de verificación
        """
        url = f"{self.base_url}/get-adeudo/verifications"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        raw = resp.json()

        salida = {"raw": raw}

        if "dataa" in raw and isinstance(raw["dataa"], str):
            payload = raw["dataa"]
            # 1) intenta descifrar
            try:
                payload = self.encryptor._desencriptar(payload)
            except Exception:
                pass
            # 2) intenta parsear como JSON
            try:
                import json
                obj = json.loads(payload)
                salida.update({
                    "dataa": obj.get("dataa", ""),
                    "datab": obj.get("datab", ""),
                    "datac": obj.get("datac", ""),
                    "datad": obj.get("datad", "")
                })
                return salida
            except Exception:
                pass

        # Normalización defensiva si vino por campos directos
        for k in ("dataa", "datab", "datac", "datad"):
            if k in raw:
                v = raw[k]
                if isinstance(v, str):
                    try:
                        v = self.encryptor._desencriptar(v)
                    except Exception:
                        pass
                salida[k] = v

        return salida

    def obtener_poliza_seguro(self, user_id: str, placa: str) -> Dict:
        """
        POST /get-policy/vehicle - Póliza de seguro vigente.
        
        Campos esperados:
        - dataa: nombre en póliza
        - datab: número de póliza
        - datac: URL de la póliza
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict con información de la póliza
        """
        url = f"{self.base_url}/get-policy/vehicle"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        data = resp.json()

        out: Dict = {}
        if "dataa" in data:
            try:
                out["dataa"] = self.encryptor._desencriptar(data["dataa"])
            except Exception:
                out["dataa"] = data["dataa"]

        if "datab" in data:
            try:
                out["datab"] = self.encryptor._desencriptar(data["datab"])
            except Exception:
                out["datab"] = data["datab"]

        if "datac" in data:
            try:
                out["datac"] = self.encryptor._desencriptar(data["datac"])
            except Exception:
                out["datac"] = data["datac"]

        return out or data

    def obtener_recibos_pago(self, user_id: str, placa: str) -> Dict:
        """
        POST /get-receipts/vehicle - Lista de recibos de pago del vehículo.
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict con estructura: {"dataa": [{"url": "...", "anio": 2025, ...}]}
        """
        url = f"{self.base_url}/get-receipts/vehicle"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        data = resp.json()

        # El servicio puede empaquetar la lista dentro de 'dataa' (cifrada o como str JSON)
        if "dataa" in data and isinstance(data["dataa"], str):
            try:
                from json import loads
                try:
                    plano = self.encryptor._desencriptar(data["dataa"])
                    lista = loads(plano)
                except Exception:
                    lista = loads(data["dataa"])
                return {"dataa": lista}
            except Exception:
                pass

        return data

    def obtener_fotomultas(self, user_id: str, placa: str) -> Dict:
        """
        POST /get-fotomultas - Fotomultas por vehículo.
        
        El backend puede devolver:
        - dataa: lista de objetos (en claro)
        - dataa: string cifrado que al descifrar es JSON con la lista
        
        Args:
            user_id: ID del usuario
            placa: Placa del vehículo
            
        Returns:
            Dict normalizado: {"dataa": [...fotomultas...]}
        """
        url = f"{self.base_url}/get-fotomultas"
        body = {
            "dataa": self.encryptor._encriptar(user_id),
            "datab": self.encryptor._encriptar(placa)
        }
        resp = requests.post(url, headers=self.headers, json=body, timeout=self.timeout)
        raw = resp.json()

        if isinstance(raw, dict) and isinstance(raw.get("dataa"), str):
            try:
                # 1) intentar descifrar → texto JSON
                dec = self.encryptor._desencriptar(raw["dataa"])
                import json
                lista = json.loads(dec)
                return {"dataa": lista}
            except Exception:
                # 2) quizá ya era un str JSON en claro
                try:
                    import json
                    lista = json.loads(raw["dataa"])
                    return {"dataa": lista}
                except Exception:
                    pass

        return raw
    
    # ==========================================================================
    # ORQUESTADORES COMPLEJOS (Métodos con dependencias entre APIs)
    # ==========================================================================
    
    def obtener_info_completa(
        self,
        user_id: str,
        placas_filtro: Optional[List[str]] = None
    ) -> Dict:
        """
        Orquestador principal: Vehículos + Adeudos (Tenencia + Verificación).
        
        DEPENDENCIAS CRÍTICAS:
        ----------------------
        1. PRIMERO: obtener_vehiculos(user_id) → obtiene lista de placas
        2. LUEGO: Para cada placa:
           - obtener_adeudo(user_id, placa) → adeudo de tenencia
           - obtener_adeudos_verificacion(user_id, placa) → estado de verificación
        
        ORDEN IMPORTANTE: Sin vehículos no hay placas para consultar.
        
        Args:
            user_id: ID del usuario en AppQro
            placas_filtro: Lista opcional de placas específicas a consultar
            
        Returns:
            Dict con estructura:
            {
                "success": bool,
                "vehiculos": [...],  # Lista ordenada por placa ASC
                "adeudos": {placa: {pending, total, status}},  # Compat tenencia
                "adeudos_detalle": {
                    placa: {
                        "tenencia": {pending, total, status},
                        "verificacion": {vigente, mensaje, semestre, anio, clave}
                    }
                }
            }
        """
        out: Dict = {
            "success": False,
            "error": None,
            "vehiculos": [],
            "adeudos": {},
            "adeudos_detalle": {}
        }

        try:
            # (1) DEPENDENCIA CRÍTICA: Obtener vehículos primero
            logger.info(f"[API_COMPLETA] Consultando vehículos para user_id={user_id}")
            rveh = self.obtener_vehiculos(user_id)
            vehiculos = rveh.get("dataa", [])
            
            if not isinstance(vehiculos, list):
                out["error"] = "No se encontraron vehículos"
                return out

            # Filtrar placas si se especificaron
            if placas_filtro:
                placas_set = set(placas_filtro)
                vehiculos = [v for v in vehiculos if v.get("placa") in placas_set]

            # Normalizar vehículos a esquema estable
            vehiculos_norm = []
            for v in vehiculos:
                vehiculos_norm.append({
                    "placa": self._clean_str(v.get("placa", "")),
                    "marca": self._clean_str(v.get("marca", "")),
                    "modelo": self._to_int(v.get("modelo"), default=v.get("modelo")),
                    "anio": self._to_int(v.get("anio"), default=v.get("anio")),
                    "color": self._clean_str(v.get("color", "")),
                    "tipo": self._clean_str(v.get("tipo", "")),
                    "sublinea": self._clean_str(v.get("sublinea", "")),
                    "tipo_usuario": self._clean_str(v.get("tipo_usuario", "")),
                    "fecha_registro": self._clean_str(v.get("fecha_registro", "")),
                })

            # ORDEN: por placa ASC
            vehiculos_norm.sort(key=lambda x: x.get("placa") or "")
            out["vehiculos"] = vehiculos_norm
            
            logger.info(f"[API_COMPLETA] {len(vehiculos_norm)} vehículos encontrados")

            # (2) Adeudos por placa (acumuladores temporales)
            temp_adeudos: Dict[str, Dict] = {}
            temp_detalle: Dict[str, Dict] = {}

            for v in vehiculos_norm:
                placa = v["placa"]
                if not placa:
                    continue

                if placa not in temp_detalle:
                    temp_detalle[placa] = {"tenencia": {}, "verificacion": {}}

                # 2a) DEPENDENCIA: Tenencia/Refrendo
                try:
                    logger.debug(f"[API_COMPLETA] Consultando tenencia para {placa}")
                    ten = self.obtener_adeudo(user_id, placa)
                    pending = ten.get("dataa", 0)
                    total = ten.get("datac", 0)
                    status = ten.get("datad", ten.get("message", ""))

                    # Compat
                    temp_adeudos[placa] = {
                        "pending": pending,
                        "total": total,
                        "status": status
                    }

                    # Detalle tipado
                    temp_detalle[placa]["tenencia"] = {
                        "pending": self._to_int(pending, default=pending),
                        "total": self._to_float(total, default=total),
                        "status": self._clean_str(status),
                    }
                except Exception as e:
                    logger.error(f"[API_COMPLETA] Error tenencia {placa}: {e}")
                    temp_adeudos[placa] = {"pending": 0, "total": 0, "status": f"error: {e}"}
                    temp_detalle[placa]["tenencia"] = {"error": str(e)}

                # 2b) DEPENDENCIA: Verificación
                try:
                    logger.debug(f"[API_COMPLETA] Consultando verificación para {placa}")
                    ver = self.obtener_adeudos_verificacion(user_id, placa)
                    mensaje = ver.get("dataa", "")
                    sem = ver.get("datab", "")
                    anio = ver.get("datac", "")
                    clave = ver.get("datad", "")

                    # Si 'datab' es booleano-like → 'vigente' bool; si es número → semestre
                    vigente = None
                    semestre_num = None
                    
                    if isinstance(sem, (str, bool, int)):
                        vb = self._to_bool(sem)
                        if isinstance(vb, bool):
                            vigente = vb
                        if vigente is None:
                            semestre_num = self._to_int(sem, default=None)

                    temp_detalle[placa]["verificacion"] = {
                        "vigente": vigente,
                        "mensaje": self._clean_str(mensaje),
                        "semestre": semestre_num,
                        "anio": anio,
                        "clave": clave
                    }
                except Exception as e:
                    logger.error(f"[API_COMPLETA] Error verificación {placa}: {e}")
                    temp_detalle[placa]["verificacion"] = {"error": str(e)}

            # (3) ORDEN final por placa ASC
            placas_orden = sorted([p["placa"] for p in vehiculos_norm if p.get("placa")])

            out["adeudos"] = {placa: temp_adeudos.get(placa, {}) for placa in placas_orden}
            out["adeudos_detalle"] = {placa: temp_detalle.get(placa, {}) for placa in placas_orden}

            out["success"] = True
            logger.info(f"[API_COMPLETA] Completado exitosamente para {len(placas_orden)} placas")
            return out

        except Exception as e:
            logger.error(f"[API_COMPLETA] Error general: {e}", exc_info=True)
            out["error"] = str(e)
            return out

    def obtener_recibos_ordenados(self, user_id: str, compact: bool = True) -> Dict:
        """
        Orquestador: Recibos de pago clasificados por tipo.
        
        DEPENDENCIAS CRÍTICAS:
        ----------------------
        1. PRIMERO: obtener_vehiculos(user_id) → obtiene placas
        2. LUEGO: Para cada placa → obtener_recibos_pago(user_id, placa)
        
        Args:
            user_id: ID del usuario
            compact: Si True, retorna lista plana; si False, dict por placa
            
        Returns:
            Si compact=True:
            {
                "ok": true,
                "recibos": [
                    {"pl": "ABC123", "yr": 2025, "fec": "21/Ene/2025", "tipo": "refrendo", ...}
                ]
            }
            
            Si compact=False:
            {
                "success": true,
                "recibos_por_placa": {
                    "ABC123": [{"url": "...", "anio": 2025, "concepto": "...", ...}]
                }
            }
        """
        try:
            # (1) DEPENDENCIA: Obtener vehículos primero
            logger.info(f"[API_RECIBOS] Consultando vehículos para user_id={user_id}")
            rveh = self.obtener_vehiculos(user_id)
            vehiculos = rveh.get("dataa", [])
            
            if not isinstance(vehiculos, list):
                return {"ok": False, "error": "No se encontraron vehículos"} if compact \
                       else {"success": False, "recibos_por_placa": {}, "error": "No se encontraron vehículos"}
        except Exception as e:
            return {"ok": False, "error": f"vehiculos: {e}"} if compact \
                   else {"success": False, "recibos_por_placa": {}, "error": f"vehiculos: {e}"}

        def _clasificar(concepto: str) -> str:
            """Clasifica recibo por concepto."""
            if not isinstance(concepto, str):
                return "otro"
            c = concepto.lower()
            if "refrendo" in c: return "refrendo"
            if "tenencia" in c: return "tenencia"
            return "otro"

        def _to_year(value):
            try: return int(str(value).strip())
            except Exception: return value

        def _parse_fecha(value: str):
            """Parsea fecha a datetime si es posible."""
            if not isinstance(value, str): return None
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d-%m-%y"):
                try: return datetime.strptime(value, fmt)
                except Exception: continue
            return None

        def _orden_key(item: Dict):
            """Key de ordenamiento: año DESC, fecha DESC, concepto ASC."""
            f = _parse_fecha(item.get("fecha"))
            try: y_ord = int(item.get("anio"))
            except Exception: y_ord = -1
            ts = -10**12
            if f is not None:
                try: ts = f.timestamp()
                except Exception: pass
            return (-y_ord, -ts, item.get("concepto", "") or "")

        # (2) Recopilar recibos por placa
        temp: Dict[str, List[Dict]] = {}
        for v in vehiculos:
            placa = (v or {}).get("placa")
            if not placa: continue
            
            try:
                logger.debug(f"[API_RECIBOS] Consultando recibos para {placa}")
                resp = self.obtener_recibos_pago(user_id, placa)
            except Exception:
                temp[placa] = []
                continue

            lista = resp.get("dataa", resp) if isinstance(resp, dict) else resp
            if not isinstance(lista, list):
                temp[placa] = []
                continue

            norm: List[Dict] = []
            for it in lista:
                url = it.get("url") or it.get("dataa") or ""
                anio = it.get("anio") or it.get("datab") or it.get("year")
                concepto = it.get("concepto") or it.get("datac") or it.get("desc") or ""
                fecha = it.get("fecha") or it.get("datad") or it.get("date") or ""
                norm.append({
                    "url": url,
                    "anio": _to_year(anio),
                    "concepto": concepto,
                    "fecha": fecha,
                    "tipo": _clasificar(concepto),
                    "placa": placa
                })
            norm.sort(key=_orden_key)
            temp[placa] = norm

        placas_orden = sorted(temp.keys())
        logger.info(f"[API_RECIBOS] Recibos recopilados para {len(placas_orden)} placas")

        if not compact:
            return {
                "success": True,
                "recibos_por_placa": {pl: temp[pl] for pl in placas_orden},
                "error": None
            }

        # Compacto: lista plana
        flat: List[Dict] = []
        for pl in placas_orden:
            for r in temp[pl]:
                flat.append({
                    "pl": pl,
                    "yr": r.get("anio"),
                    "fec": r.get("fecha"),
                    "tipo": r.get("tipo"),
                    "conc": r.get("concepto"),
                    "url": r.get("url"),
                })
        return {"ok": True, "recibos": flat}

    def obtener_fotomultas_usuario(
        self,
        user_id: Optional[str] = None,
        placas: Optional[List[str]] = None,
        modo: str = "auto",
        compact: bool = True
    ) -> Dict:
        """
        Orquestador: Fotomultas de todas las placas del usuario.
        
        DEPENDENCIAS CRÍTICAS:
        ----------------------
        - Si modo="auto":
          1. PRIMERO: obtener_vehiculos(user_id) → obtiene placas
          2. LUEGO: Para cada placa → obtener_fotomultas(user_id, placa)
        - Si modo="manual":
          1. Usa la lista de placas proporcionada
          2. Para cada placa → obtener_fotomultas(user_id, placa)
        
        Args:
            user_id: ID del usuario (requerido si modo="auto")
            placas: Lista manual de placas (requerido si modo="manual")
            modo: "auto" | "manual"
            compact: True → lista plana; False → dict por placa
            
        Returns:
            Si compact=True:
            {
                "ok": true,
                "fotomultas": [
                    {"pl": "ABC123", "folio": "...", "monto": 500.0, ...}
                ]
            }
            
            Si compact=False:
            {
                "ok": true,
                "por_placa": {
                    "ABC123": [{"pl": "ABC123", ...}]
                }
            }
        """
        # (1) Obtener placas según modo
        placas_finales: List[str] = []
        
        if modo == "manual":
            placas_finales = [self._clean_str(p) for p in (placas or []) if p]
            if not placas_finales:
                return {"ok": False, "error": "Debe proporcionar 'placas' en modo manual."}
        else:
            # modo "auto": DEPENDENCIA crítica en obtener_vehiculos
            if not user_id:
                return {"ok": False, "error": "Falta 'user_id' para modo=auto."}
            
            logger.info(f"[API_FOTOMULTAS] Modo auto: consultando vehículos para user_id={user_id}")
            rveh = self.obtener_vehiculos(user_id)
            lista = rveh.get("dataa", [])
            
            if not isinstance(lista, list) or not lista:
                return {"ok": True, "fotomultas": []} if compact else {"ok": True, "por_placa": {}}
            
            placas_finales = sorted([self._clean_str(v.get("placa", "")) for v in lista if v.get("placa")])

        # (2) Consultar fotomultas por placa
        por_placa = {}
        for pl in placas_finales:
            try:
                logger.debug(f"[API_FOTOMULTAS] Consultando fotomultas para {pl}")
                raw = self.obtener_fotomultas(user_id or "", pl)
                
                items = []
                if isinstance(raw, dict):
                    arr = raw.get("dataa", raw.get("return", []))
                    if isinstance(arr, dict):
                        # Caso "sin multas" → vacío
                        arr = []
                    if isinstance(arr, list):
                        items = [self._normalizar_fm_item(x or {}, pl) for x in arr]
                por_placa[pl] = items
            except Exception as e:
                logger.error(f"[API_FOTOMULTAS] Error en {pl}: {e}")
                por_placa[pl] = [{"pl": pl, "error": f"{e}"}]

        logger.info(f"[API_FOTOMULTAS] Fotomultas consultadas para {len(placas_finales)} placas")

        if not compact:
            return {"ok": True, "por_placa": por_placa}

        # (3) Compacto: lista plana
        flat = []
        for pl, arr in por_placa.items():
            flat.extend(arr)
        
        return {"ok": True, "fotomultas": flat}


# ==============================================================================
# SECCIÓN 3: NODO LANGGRAPH
# ==============================================================================

async def api_query_node(state: PipelineState) -> Dict[str, Any]:
    """
    Nodo LangGraph para ejecutar consultas a APIs AppQro.
    
    INPUTS del estado:
    ------------------
    - user_id: str (ID del usuario en AppQro) - REQUERIDO
    - api_query_type: Literal["info_completa", "recibos", "fotomultas", "vehiculos"]
    
    OUTPUTS al estado:
    ------------------
    - api_results: Dict (datos estructurados de la API)
    - api_error: Optional[str] (error si ocurrió)
    - api_latency_ms: int (latencia de la consulta)
    
    Tipos de consulta soportados:
    ------------------------------
    1. "info_completa": Vehículos + Adeudos (tenencia + verificación) - TODOS del user
    2. "recibos": Recibos de pago clasificados
    3. "fotomultas": Fotomultas del usuario
    4. "vehiculos": Solo lista de vehículos
    
    NOTA: La API devuelve TODOS los vehículos asociados al user_id.
          No se requiere especificar placas.
    
    Ejemplo de uso:
    ---------------
    ```python
    state = PipelineState(
        user_id="96286",
        api_query_type="info_completa"
    )
    result = await api_query_node(state)
    # result["api_results"] contiene TODOS los vehículos y adeudos del usuario
    ```
    """
    import time
    
    logger.info("[API_QUERY_NODE] Iniciando consulta AppQro")
    
    # Solo necesitamos user_id para consultar la API
    user_id = state.get("user_id")
    query_type = state.get("api_query_type", "info_completa")
    
    # Validar que tengamos user_id
    if not user_id:
        logger.error("[API_QUERY_NODE] Falta user_id en el estado")
        return {
            "api_results": None,
            "api_error": "user_id requerido para consultas AppQro",
            "api_latency_ms": 0
        }
    
    logger.info(f"[API_QUERY_NODE] user_id={user_id}, tipo={query_type}")
    
    # Inicializar cliente
    client = AppQroAPIClient()
    
    # Ejecutar consulta según tipo
    start = time.time()
    results = None
    error = None
    
    try:
        if query_type == "info_completa":
            # Obtener TODOS los vehículos del usuario (sin filtro de placas)
            results = client.obtener_info_completa(user_id, placas_filtro=None)
        
        elif query_type == "recibos":
            results = client.obtener_recibos_ordenados(user_id, compact=True)
        
        elif query_type == "fotomultas":
            results = client.obtener_fotomultas_usuario(
                user_id=user_id,
                modo="auto",
                compact=True
            )
        
        elif query_type == "vehiculos":
            results = client.obtener_vehiculos(user_id)
        
        else:
            error = f"Tipo de consulta no soportado: {query_type}"
            logger.error(f"[API_QUERY_NODE] {error}")
    
    except Exception as e:
        error = f"Error en consulta AppQro: {str(e)}"
        logger.error(f"[API_QUERY_NODE] {error}", exc_info=True)
    
    latency_ms = int((time.time() - start) * 1000)
    
    logger.info(f"[API_QUERY_NODE] Completado en {latency_ms}ms, error={error is not None}")
    
    return {
        "api_results": results,
        "api_error": error,
        "api_latency_ms": latency_ms
    }
