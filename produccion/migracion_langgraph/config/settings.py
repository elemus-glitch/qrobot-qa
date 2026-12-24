"""
Configuración centralizada del sistema.

Todas las URLs, credenciales y parámetros configurables.
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Carga variables de .env si existe (ignorado si no hay archivo)
load_dotenv()

# Ruta por defecto a los JSON canónicos dentro del repo (produccion/tramites)
_DEFAULT_TRAMITES_DIR = str(Path(__file__).resolve().parents[2] / "tramites")


@dataclass
class Settings:
    """Configuración global del sistema RAG LangGraph."""
    
    # === PostgreSQL ===
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: int = int(os.getenv("DB_PORT", "5434"))  # PostgreSQL directo (PgBouncer auth issue)
    DB_NAME: str = os.getenv("DB_NAME", "asistente_qro")
    DB_USER: str = os.getenv("DB_USER", "uia_dev2")
    DB_PASS: str = os.getenv("DB_PASS", "changeme")
    
    # === Microservicios LLM ===
    # Jina Embeddings (768 dims)
    JINA_URL: str = os.getenv("JINA_URL", "http://localhost:8100")
    
    # GLiNER2 (Clasificación y Extracción de Entidades - FASE 0-3)
    GLINER2_URL: str = os.getenv("GLINER2_URL", "http://localhost:8300")
    GLINER2_TIMEOUT: int = int(os.getenv("GLINER2_TIMEOUT", "30"))  # segundos

    # Modo del Router / Analizador de Intenciones:
    # - fast_path_oci: reglas deterministas (<5ms) + mini-clasificador OCI (~400ms) solo si categoria=="incierto" (recomendado, sin GLiNER2)
    # - fast_path: 100% reglas deterministas (<5ms) + OCI Vector Store global si hay duda (sin GLiNER2)
    # - gliner2: modo anterior llamando al contenedor GLiNER2 en :8300 (rollback inmediato)
    ROUTER_MODE: str = os.getenv("ROUTER_MODE", "fast_path_oci").lower()
    OCI_ROUTER_MAX_TOKENS: int = int(os.getenv("OCI_ROUTER_MAX_TOKENS", "15"))
    
    # Mistral/Qwen 7B (Clasificación - FASE 2)
    CLASSIFIER_URL: str = os.getenv("CLASSIFIER_URL", "http://localhost:8580/v1")
    CLASSIFIER_MODEL: str = "mistralai/Mistral-7B-Instruct-v0.3"
    
    # Mistral 7B (Generación)
    GENERATOR_URL: str = os.getenv("GENERATOR_URL", "http://localhost:8580/v1")
    GENERATOR_MODEL: str = os.getenv("GENERATOR_MODEL", "/models/mistral-7b-v0.2-awq")
    
    # Canary-1b-v2 (STT/AST)
    CANARY_STT_URL: str = os.getenv("CANARY_STT_URL", "http://localhost:8400")
    
    
    # === Datos Canónicos ===
    TRAMITES_DIR: str = os.getenv("TRAMITES_DIR", _DEFAULT_TRAMITES_DIR)

    # === RAG backend (OCI Vector Store / Object Storage / local / legacy) ===
    # oci_vector_store: búsqueda semántica contra OCI Generative AI Vector Store (default)
    # local: retrieval TF-IDF sobre produccion/tramites (solo opt-in)
    # oci_object_storage: descarga/ranking de documentos desde bucket OCI
    # legacy: sin contexto (comportamiento histórico)
    RAG_BACKEND: str = os.getenv("RAG_BACKEND", "oci_vector_store").lower()
    RAG_TOP_K: int = int(os.getenv("RAG_TOP_K", "5"))
    RAG_MAX_CONTEXT_CHARS: int = int(os.getenv("RAG_MAX_CONTEXT_CHARS", "6000"))
    RAG_FALLBACK_LOCAL: bool = os.getenv("RAG_FALLBACK_LOCAL", "false").lower() in ("1", "true", "yes")

    # === OCI Generative AI Vector Store ===
    OCI_VECTOR_STORE_ENABLED: bool = os.getenv("OCI_VECTOR_STORE_ENABLED", "true").lower() in ("1", "true", "yes")
    OCI_VECTOR_STORE_ID: str = os.getenv("OCI_VECTOR_STORE_ID", "")
    OCI_VECTOR_STORE_ENDPOINT: str = os.getenv(
        "OCI_VECTOR_STORE_ENDPOINT",
        "https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1",
    )
    OCI_VECTOR_STORE_TOP_K: int = int(os.getenv("OCI_VECTOR_STORE_TOP_K", "10"))
    OCI_VECTOR_STORE_TIMEOUT: int = int(os.getenv("OCI_VECTOR_STORE_TIMEOUT", "30"))
    OCI_VECTOR_STORE_USE_FILTERS: bool = os.getenv("OCI_VECTOR_STORE_USE_FILTERS", "false").lower() in ("1", "true", "yes")

    # === OCI Object Storage ===
    OCI_OBJECT_STORAGE_ENABLED: bool = os.getenv("OCI_OBJECT_STORAGE_ENABLED", "false").lower() in ("1", "true", "yes")
    OCI_OBJECT_STORAGE_NAMESPACE: str = os.getenv("OCI_OBJECT_STORAGE_NAMESPACE", "")
    OCI_OBJECT_STORAGE_BUCKET: str = os.getenv("OCI_OBJECT_STORAGE_BUCKET", "")
    OCI_OBJECT_STORAGE_PREFIX: str = os.getenv("OCI_OBJECT_STORAGE_PREFIX", "")
    OCI_OBJECT_STORAGE_REGION: str = os.getenv("OCI_OBJECT_STORAGE_REGION", "us-phoenix-1")
    OCI_OBJECT_STORAGE_CACHE_DIR: str = os.getenv("OCI_OBJECT_STORAGE_CACHE_DIR", "")
    OCI_OBJECT_STORAGE_REFRESH_SECONDS: int = int(os.getenv("OCI_OBJECT_STORAGE_REFRESH_SECONDS", "300"))
    OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES: int = int(os.getenv("OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES", "20971520"))

    # === Qdrant (legacy, ya no requerido por el backend OCI/local) ===
    QDRANT_URL: str = os.getenv("QDRANT_URL", "http://localhost:6333")
    QDRANT_COLLECTION: str = "vehicular_contexts"
    
    # === APIs Externas (Gobierno) ===
    # AppQro2 - API oficial del Gobierno de Querétaro
    # Endpoint base para servicios externos (vehículos, tenencia, verificación, etc.)
    APPQRO_BASE_URL: str = os.getenv(
        "APPQRO_BASE_URL",
        "https://appqro2.queretaro.gob.mx/index.php/external"
    )
    
    # Credenciales de autenticación (encriptadas en headers)
    # Los secretos deben venir de variables de entorno/gestor de secretos (sin defaults).
    APPQRO_USER: str = os.getenv("APPQRO_USER", "external_ia_user")
    APPQRO_PASSWORD: str = os.getenv("APPQRO_PASSWORD", "")
    
    # AES-CBC 128 bits - Key e IV fijos compartidos por convenio gubernamental
    # IMPORTANTE: Estos valores son fijos y forman parte del protocolo de integración
    APPQRO_AES_KEY: str = os.getenv("APPQRO_AES_KEY", "")
    APPQRO_AES_IV: str = os.getenv("APPQRO_AES_IV", "")
    
    # Timeout específico para APIs gubernamentales (pueden ser lentas)
    APPQRO_TIMEOUT: int = int(os.getenv("APPQRO_TIMEOUT", "30"))

    # === AppQro VHI - Pase de Caja (login usuario/password -> Bearer token) ===
    PASE_CAJA_ENABLED: bool = os.getenv(
        "PASE_CAJA_ENABLED",
        os.getenv("APPQRO_PASE_ENABLED", "false"),
    ).lower() in ("1", "true", "yes")
    APPQRO_PASE_TOKEN_URL: str = os.getenv("APPQRO_PASE_TOKEN_URL", "")
    APPQRO_GENERAR_PASE_URL: str = os.getenv("APPQRO_GENERAR_PASE_URL", "")
    APPQRO_PASE_USER: str = os.getenv("APPQRO_PASE_USER", "")
    APPQRO_PASE_PASS: str = os.getenv("APPQRO_PASE_PASS", "")
    APPQRO_ID_USUARIO: str = os.getenv("APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    APPQRO_PASE_TIMEOUT: int = int(os.getenv("APPQRO_PASE_TIMEOUT", "15"))
    APPQRO_PASE_CONNECT_TIMEOUT: float = float(os.getenv("APPQRO_PASE_CONNECT_TIMEOUT", "3.0"))
    APPQRO_PASE_IDEMPOTENCY_TTL: int = int(os.getenv("APPQRO_PASE_IDEMPOTENCY_TTL", "300"))
    APPQRO_PASE_FLOW_TTL_SECONDS: int = int(os.getenv("APPQRO_PASE_FLOW_TTL_SECONDS", "900"))
    
    # === Timeouts ===
    LLM_TIMEOUT: int = 30  # segundos
    API_TIMEOUT: int = 10  # segundos

    # === Botmaker Webhook Integration ===
    BOTMAKER_TOKEN: str = os.getenv("BOTMAKER_TOKEN", "")
    BOTMAKER_API_URL: str = os.getenv("BOTMAKER_API_URL", "https://api.botmaker.com/v2.0")
    WHATSAPP_CHANNEL: str = os.getenv("WHATSAPP_CHANNEL", "raasmex-whatsapp-5215596024655")
    BM_WEBHOOK_TOKEN: str = os.getenv("BM_WEBHOOK_TOKEN", "")
    WEBHOOK_TOKEN: str = os.getenv("WEBHOOK_TOKEN", "")

    # === OCI Generative AI (Phoenix - Instance Principal) ===
    OCI_PHOENIX_CONFIG_PATH: str = os.getenv("OCI_PHOENIX_CONFIG_PATH", "/etc/qrobot/phoenix.json")
    OCI_REGION: str = os.getenv("OCI_REGION", "")
    OCI_FQDN: str = os.getenv("OCI_FQDN", "")
    OCI_COMPARTMENT_ID: str = os.getenv("OCI_COMPARTMENT_ID", "")
    OCI_ENDPOINT_ID: str = os.getenv("OCI_ENDPOINT_ID", "")
    OCI_MODEL_ID: str = os.getenv("OCI_MODEL_ID", "")
    OCI_MAX_TOKENS: int = int(os.getenv("OCI_MAX_TOKENS", "500"))
    OCI_TEMPERATURE: float = float(os.getenv("OCI_TEMPERATURE", "0.2"))
    
    @property
    def postgres_conn_string(self) -> str:
        """Connection string para PostgreSQL."""
        return (
            f"postgresql://{self.DB_USER}:{self.DB_PASS}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )


# Instancia global
settings = Settings()
