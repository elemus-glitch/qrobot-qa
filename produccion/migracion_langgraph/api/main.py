"""
API REST con FastAPI - Sistema RAG Querétaro

Expone el pipeline LangGraph como API REST con soporte de streaming.

Endpoints:
- POST /chat          - Invocación síncrona
- POST /chat/stream   - Streaming con Server-Sent Events
- GET  /health        - Health check
- GET  /docs          - Documentación Swagger

Uso:
    uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.endpoints import chat, health, botmaker

# Configurar logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifecycle events para el servidor.
    
    Startup: Compila el grafo (Singleton)
    Shutdown: Cleanup si es necesario
    """
    # Startup
    logger.info("[API] Iniciando servidor...")
    from langgraph_core import get_application
    app_instance = await get_application()
    logger.info(f"[API] Grafo compilado: {app_instance is not None}")
    
    yield
    
    # Shutdown
    logger.info("[API] Cerrando servidor...")


# Crear aplicación FastAPI
app = FastAPI(
    title="API RAG - Gobierno de Querétaro",
    description="Sistema de asistente conversacional para trámites vehiculares con streaming",
    version="1.0.0 - FASE 1",
    lifespan=lifespan
)

# Configurar CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # En producción: especificar dominios permitidos
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Incluir routers (solo texto + webhook Botmaker)
app.include_router(chat.router)
app.include_router(health.router)
app.include_router(botmaker.router)


@app.get("/")
async def root():
    """Root endpoint con información básica"""
    return {
        "message": "API RAG - Gobierno de Querétaro",
        "version": "1.0.0-FASE1",
        "endpoints": {
            "chat": "POST /chat",
            "chat_stream": "POST /chat/stream",
            "botmaker_webhook": "POST /webhook/botmaker",
            "botmaker_webhook_sync": "POST /webhook/botmaker/sync",
            "botmaker_action": "POST /webhook/botmaker/action",
            "health": "GET /health",
            "docs": "GET /docs"
        }
    }


if __name__ == "__main__":
    import uvicorn
    logger.info("[API] Iniciando servidor en http://0.0.0.0:8090")
    uvicorn.run(app, host="0.0.0.0", port=8090)