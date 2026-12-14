"""
Configuración centralizada del sistema.

Todas las URLs, credenciales y parámetros configurables.
"""
import os
from dataclasses import dataclass
from dotenv import load_dotenv

# Carga variables de .env si existe (ignorado si no hay archivo)
load_dotenv()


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
    GLINER2_TIMEOUT: int = 5  # segundos
    
    # Mistral/Qwen 7B (Clasificación - FASE 2)
    CLASSIFIER_URL: str = os.getenv("CLASSIFIER_URL", "http://localhost:8580/v1")
    CLASSIFIER_MODEL: str = "mistralai/Mistral-7B-Instruct-v0.3"
    
    # Mistral 7B (Generación)
    GENERATOR_URL: str = os.getenv("GENERATOR_URL", "http://localhost:8580/v1")
    GENERATOR_MODEL: str = os.getenv("GENERATOR_MODEL", "/models/mistral-7b-v0.2-awq")
    
    # Canary-1b-v2 (STT/AST)
    CANARY_STT_URL: str = os.getenv("CANARY_STT_URL", "http://localhost:8400")
    
    
    # === Datos Canónicos ===
    TRAMITES_DIR: str = os.getenv(
        "TRAMITES_DIR",
        "/data/ai-projects/uia_dev/migracion/data/tramites"
    )
    
    # === Qdrant (FASE 6 - Opcional) ===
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
    APPQRO_USER: str = os.getenv("APPQRO_USER", "external_ia_user")
    APPQRO_PASSWORD: str = os.getenv("APPQRO_PASSWORD", "Tg7!pQ2zL4m@e6RtXy#1Vb8$wR")
    
    # AES-CBC 128 bits - Key e IV fijos compartidos por convenio gubernamental
    # IMPORTANTE: Estos valores son fijos y forman parte del protocolo de integración
    APPQRO_AES_KEY: str = os.getenv("APPQRO_AES_KEY", "b3e1a7c2d4f8e9b6a1c5d2e7f3b4a8c9")
    APPQRO_AES_IV: str = os.getenv("APPQRO_AES_IV", "c7f2e1b4a9d8c3e6f5b2a4d7e8c1f0b3")
    
    # Timeout específico para APIs gubernamentales (pueden ser lentas)
    APPQRO_TIMEOUT: int = int(os.getenv("APPQRO_TIMEOUT", "30"))
    
    # === Timeouts ===
    LLM_TIMEOUT: int = 30  # segundos
    API_TIMEOUT: int = 10  # segundos

    # === Botmaker Webhook Integration ===
    BOTMAKER_TOKEN: str = os.getenv("BOTMAKER_TOKEN", "")
    BOTMAKER_API_URL: str = os.getenv("BOTMAKER_API_URL", "https://api.botmaker.com/v2.0")
    WHATSAPP_CHANNEL: str = os.getenv("WHATSAPP_CHANNEL", "raasmex-whatsapp-5215596024655")
    BM_WEBHOOK_TOKEN: str = os.getenv("BM_WEBHOOK_TOKEN", "F8C4ED44347A4CCA02549B65B25DE6C52F08DBEB")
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
