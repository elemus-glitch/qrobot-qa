"""
GLiNER2 Service - Named Entity Recognition (Production Ready)
Servicio optimizado para extracción de entidades usando GLiNER2-large con GPU
"""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import List, Dict, Optional
import logging
import torch
import time

# Configurar logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="GLiNER2 Entity Extraction Service",
    description="Production-ready entity extraction with GPU support and batch processing",
    version="2.0.0"
)

# Global model variable
model = None
device = None

# Entity types para trámites vehiculares (expandido)
DEFAULT_ENTITY_TYPES = [
    "persona",           # Nombres de personas
    "placa",             # Placas vehiculares
    "vehiculo_marca",    # Marca del vehículo
    "vehiculo_modelo",   # Modelo del vehículo
    "tramite",           # Tipo de trámite
    "folio",             # Número de folio
    "curp",              # CURP
    "vin",               # VIN del vehículo
    "numero_motor",      # Número de motor
    "rfc",               # RFC
    "telefono",          # Teléfono
    "email",             # Correo electrónico
    "fecha",             # Fechas
    "lugar",             # Lugares/módulos
    "documento"          # Documentos (tarjeta circulación, etc.)
]


class BatchExtractRequest(BaseModel):
    """Request para batch processing"""
    texts: List[str]
    entity_types: Optional[List[str]] = None
    threshold: Optional[float] = 0.4


class ClassificationTask(BaseModel):
    """Una tarea de clasificación"""
    name: str
    labels: List[str]
    multi_label: bool = False
    threshold: float = 0.3


class ClassifyRequest(BaseModel):
    """Request para clasificación de texto"""
    text: str
    tasks: List[ClassificationTask]
    include_confidence: bool = False


class CombinedRequest(BaseModel):
    """Request para schema combinado (extracción + clasificación)"""
    text: str
    schema: Dict  # Schema flexible con entities y classifications
    threshold: float = 0.3
    include_confidence: bool = False


class EntityResult(BaseModel):
    """Resultado de extracción de entidades"""
    entities: Dict[str, List[str]]


class ExtractRequest(BaseModel):
    """Request para extracción de entidades (single o batch)"""
    text: str | List[str]
    entity_types: Optional[List[str]] = None
    threshold: float = 0.5
    batch_size: Optional[int] = None


class Entity(BaseModel):
    """Entidad extraída"""
    text: str
    label: str
    score: float


class ExtractResponse(BaseModel):
    """Response con entidades extraídas"""
    result: Dict
    latency_ms: float
    device: str
    count: int  # Número de textos procesados


@app.on_event("startup")
async def load_model():
    """Cargar modelo GLiNER2-large al iniciar el servicio"""
    global model, device
    try:
        logger.info("=" * 80)
        logger.info("INICIANDO GLiNER2 SERVICE")
        logger.info("=" * 80)
        
        # Detectar dispositivo
        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"Device detectado: {device}")
        
        if device == "cuda":
            gpu_name = torch.cuda.get_device_name(0)
            logger.info(f"GPU: {gpu_name}")
            logger.info(f"CUDA Version: {torch.version.cuda}")
        
        # Importar GLiNER2
        logger.info("Importando GLiNER2...")
        from gliner2 import GLiNER2
        
        # Cargar modelo local (pre-descargado)
        model_path = "/app/models/gliner2-large-v1"
        logger.info(f"Cargando modelo desde: {model_path}")
        
        model = GLiNER2.from_pretrained(model_path)
        model = model.to(device)
        
        logger.info("=" * 80)
        logger.info(f"✅ MODELO CARGADO EXITOSAMENTE EN {device.upper()}")
        logger.info("=" * 80)
        
    except Exception as e:
        logger.error("=" * 80)
        logger.error(f"❌ ERROR CARGANDO MODELO: {e}")
        logger.error("=" * 80)
        raise


@app.post("/extract_entities", response_model=ExtractResponse)
async def extract_entities(request: ExtractRequest):
    """
    Extrae entidades nombradas del texto.
    Soporta procesamiento single y batch.
    
    Args:
        request: Contiene texto(s) y opcionalmente los tipos de entidades
        
    Returns:
        Entidades encontradas con latencia y device info
    """
    if model is None:
        raise HTTPException(status_code=503, detail="Model not loaded")
    
    try:
        t_start = time.time()
        
        # Usar entity types especificados o defaults
        entity_types = request.entity_types or DEFAULT_ENTITY_TYPES
        
        # Detectar si es batch o single
        is_batch = isinstance(request.text, list)
        
        if is_batch:
            batch_size = request.batch_size or len(request.text)
            logger.info(f"Batch extraction: {len(request.text)} texts, batch_size={batch_size}")
            
            results = model.batch_extract_entities(
                request.text,
                entity_types,
                batch_size=min(batch_size, 4096),  # Límite seguro
                threshold=request.threshold
            )
            count = len(request.text)
        else:
            logger.info(f"Single extraction: '{request.text[:50]}...'")
            
            results = model.extract_entities(
                request.text,
                entity_types,
                threshold=request.threshold
            )
            count = 1
        
        latency = (time.time() - t_start) * 1000
        
        logger.info(f"✅ Procesados {count} textos en {latency:.2f}ms ({latency/count:.2f}ms/text)")
        
        return ExtractResponse(
            result={"entities": results},
            latency_ms=latency,
            device=device,
            count=count
        )
        
    except Exception as e:
        logger.error(f"❌ Error durante extracción: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Mantener endpoint legacy /extract para retrocompatibilidad
@app.post("/extract")
async def extract_legacy(request: ExtractRequest):
    """Legacy endpoint - redirige a /extract_entities"""
    return await extract_entities(request)


@app.get("/health")
async def health():
    """Health check endpoint"""
    if model is None:
        return {"status": "unhealthy", "reason": "model not loaded"}
    
    return {
        "status": "healthy",
        "model": "gliner2-large-v1 (local)",
        "model_path": "/app/models/gliner2-large-v1",
        "device": device,
        "cuda_available": torch.cuda.is_available(),
        "gpu_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "default_entity_types": DEFAULT_ENTITY_TYPES
    }


@app.post("/classify")
async def classify_text(request: ClassifyRequest):
    """
    Clasifica texto en múltiples dimensiones usando GLiNER2 classification.
    
    Args:
        request: Texto y tareas de clasificación
        
    Returns:
        Clasificaciones para cada tarea
    """
    if model is None:
        raise HTTPException(status_code=503, detail="Model not loaded")
    
    try:
        t_start = time.time()
        
        # Crear schema con todas las tareas
        schema = model.create_schema()
        
        for task in request.tasks:
            schema = schema.classification(
                task.name,
                task.labels,
                multi_label=task.multi_label,
                cls_threshold=task.threshold
            )
        
        # Ejecutar extracción con schema
        results = model.extract(
            request.text,
            schema,
            include_confidence=request.include_confidence
        )
        
        latency_ms = (time.time() - t_start) * 1000
        
        logger.info(f"Classification completed in {latency_ms:.0f}ms")
        
        return {
            "result": results,
            "latency_ms": latency_ms,
            "device": str(device),
            "tasks_count": len(request.tasks)
        }
        
    except Exception as e:
        logger.error(f"Error in classification: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/")
async def root():
    """Root endpoint con información del servicio"""
    return {
        "service": "GLiNER2 Entity Extraction & Classification",
        "version": "2.0.0",
        "model": "gliner2-large-v1 (local)",
        "device": device,
        "endpoints": {
            "extract_entities": "POST /extract_entities (NER)",
            "classify": "POST /classify (Text Classification)",
            "extract": "POST /extract (legacy)",
            "health": "GET /health"
        }
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8300)
# Agregar a server.py después del endpoint /classify

class CombinedRequest(BaseModel):
    """Request para schema combinado (extracción + clasificación)"""
    text: str
    schema: Dict  # Schema flexible con entities y classifications
    threshold: float = 0.3
    include_confidence: bool = False


@app.post("/extract_combined")
async def extract_combined(request: CombinedRequest):
    """
    Extrae entidades Y clasifica en UN SOLO PASO usando combined schema.
    
    Este es el endpoint MÁS EFICIENTE para el RAG pipeline.
    
    Args:
        request: Texto, schema con entities y classifications
        
    Returns:
        Extracción completa con entidades y clasificaciones
    """
    if model is None:
        raise HTTPException(status_code=503, detail="Model not loaded")
    
    try:
        t_start = time.time()
        
        # Crear schema combinado
        schema = model.create_schema()
        
        # Agregar entities
        if "entities" in request.schema:
            schema = schema.entities(request.schema["entities"])
        
        # Agregar classifications
        if "classifications" in request.schema:
            for cls in request.schema["classifications"]:
                schema = schema.classification(
                    cls["name"],
                    cls["labels"],
                    multi_label=cls.get("multi_label", False),
                    cls_threshold=cls.get("threshold", request.threshold)
                )
        
        # Ejecutar extracción combinada
        results = model.extract(
            request.text,
            schema,
            include_confidence=request.include_confidence
        )
        
        latency_ms = (time.time() - t_start) * 1000
        
        logger.info(f"Combined extraction completed in {latency_ms:.0f}ms")
        
        return {
            "result": results,
            "latency_ms": latency_ms,
            "device": str(device),
            "tasks": {
                "entities": len(request.schema.get("entities", [])),
                "classifications": len(request.schema.get("classifications", []))
            }
        }
        
    except Exception as e:
        logger.error(f"Error in combined extraction: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
