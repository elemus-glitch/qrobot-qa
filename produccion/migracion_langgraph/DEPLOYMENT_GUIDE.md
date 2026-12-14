# Guía de Despliegue: Asistente Vehicular de Querétaro (RAG + LangGraph)

Esta guía detalla los pasos para desplegar el sistema completo en un nuevo servidor.

## 1. Requisitos del Sistema

*   **OS**: Linux (Ubuntu 22.04+ recomendado).
*   **CPU**: 8+ cores recomendados.
*   **RAM**: 32GB+ recomendados (mínimo 16GB).
*   **GPU**: NVIDIA con soporte CUDA (Mínimo 8GB VRAM para Mistral cuantizado, recomendado 16GB+).
*   **Software**:
    *   Docker Engine & Docker Compose.
    *   NVIDIA Container Toolkit (para soporte de GPU en Docker).
    *   Python 3.10+ (para el cliente y orquestador).
    *   Conda (opcional, recomendado para gestión de entornos).

## 2. Estructura de Directorios

El sistema se compone de dos directorios principales que deben estar al mismo nivel:

```
/ruta/al/proyecto/
├── microservicios/       # Infraestructura Docker (vLLM, PostgreSQL, Qdrant, GLiNER)
├── migracion_langgraph/  # Código fuente del orquestador RAG
└── models/               # Modelos de IA (descargados localmente)
```

## 3. Preparación de Modelos

El sistema requiere que los modelos estén descargados localmente para ser montados en los contenedores.

### 3.1 Mistral-7B-Instruct-v0.2-AWQ
Descargar en `/ruta/al/proyecto/models/mistral-7b-v0.2-awq`:
*   Fuente: [TheBloke/Mistral-7B-Instruct-v0.2-AWQ](https://huggingface.co/TheBloke/Mistral-7B-Instruct-v0.2-AWQ)
*   Archivos críticos: `config.json`, `model.safetensors`, `tokenizer.json`, etc.

### 3.2 GLiNER2
Descargar en `/ruta/al/proyecto/models/gliner2-large-v1`:
*   Fuente: Modelo `urchade/gliner_multi_pii-v1` o similar (según configuración de `gliner2_service`).

## 4. Despliegue de Infraestructura (Microservicios)

Navegar a cada carpeta en `microservicios/` y levantar los servicios. El orden recomendado es:

1.  **PostgreSQL** (Persistencia y Checkpoints):
    ```bash
    cd microservicios/postgres
    docker-compose up -d
    ```
    *Nota: Asegurarse de que la base de datos `asistente_qro` y el usuario `uia_dev2` se creen (ver scripts de init si existen).*

2.  **Qdrant** (Base de datos Vectorial):
    ```bash
    cd microservicios/qdrant
    docker-compose up -d
    ```

3.  **GLiNER Service** (Extracción de Entidades):
    ```bash
    cd microservicios/gliner2_service
    # Verificar paths de volúmenes en docker-compose.yml antes de iniciar
    docker-compose up -d
    ```

4.  **vLLM Mistral** (Inferencia LLM):
    ```bash
    cd microservicios/vllm_mistral
    # Verificar ruta de modelos en docker-compose.yml:
    # - /ruta/al/proyecto/models:/models:ro
    docker-compose up -d
    ```

Verificar que todos los servicios estén corriendo con `docker ps`.

## 5. Configuración de la Aplicación (LangGraph)

1.  **Entorno Python**:
    ```bash
    cd migracion_langgraph
    conda create -n asistente_env python=3.10
    conda activate asistente_env
    pip install -r requirements.txt
    ```

2.  **Variables de Entorno**:
    Crear archivo `.env` basado en `.env.example`. Asegurar que las URLs apunten a los servicios Docker (localhost si corren en la misma máquina):
    ```ini
    DB_HOST=localhost
    DB_PORT=5434
    QDRANT_URL=http://localhost:6333
    GLINER2_URL=http://localhost:8300
    GENERATOR_URL=http://localhost:8580/v1
    ```

3.  **Inicialización de Datos (Indexado)**:
    Poblar Qdrant con la información de trámites:
    ```bash
    python scripts/index_contexts_to_qdrant.py
    ```

## 6. Validación

Ejecutar el cliente de CLI para probar el flujo completo:

```bash
python cliente_asistente.py
```

*   **Prueba 1**: "hola" (Debe responder rápido, sin LLM).
*   **Prueba 2**: "cuanto cuesta la tenencia" (Debe consultar Qdrant y generar respuesta con Mistral).