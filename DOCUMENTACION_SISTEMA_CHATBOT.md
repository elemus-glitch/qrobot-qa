# Documentación técnica integral — Sistema de Chatbot de Trámites Vehiculares de Querétaro

> **Última actualización:** 2026-12-17  
> **Servidor de referencia:** `qrobotapp01` (`10.0.35.195`), región OCI `mx-queretaro-1`  
> **Objetivo:** explicar cómo está construido, cómo funciona por dentro, cómo se levanta y cómo se mantiene el sistema completo de chatbot, para que cualquier persona pueda retomarlo sin depender de conocimiento oral.
>
> **Nota:** esta guía describe el estado real del código en `/home/opc/qrobot-qa/produccion/`. Algunos documentos históricos (`LEVANTAMIENTO_CHATBOT.md`, `DEPLOYMENT_GUIDE.md`, `RAG_OCI_VECTOR_STORE_BUCKET.md`) contienen partes desactualizadas de etapas anteriores (Qdrant, Mistral local, Jina, etc.). Cuando haya duda, la fuente de verdad es el código y este documento.

---

## 1. Resumen ejecutivo

El sistema es un **asistente conversacional de trámites vehiculares del Estado de Querétaro**. Recibe preguntas por HTTP (directamente o desde Botmaker/WhatsApp/web), analiza la intención y entidades del usuario con un microservicio de **GLiNER2**, recupera contexto documental desde un **Vector Store gestionado de OCI Generative AI** (búsqueda semántica), arma un prompt con la información oficial y genera la respuesta final con un **endpoint dedicado de OCI Generative AI en Phoenix** usando **Instance Principal**.

En producción actualmente corren estos componentes:

| Componente | Tecnología | Dónde corre | Puerto / acceso | Función |
|---|---|---|---|---|
| API del chatbot | FastAPI + Uvicorn + LangGraph | Proceso Python en Conda `asistente-uia` | `0.0.0.0:8090` | Recibe peticiones HTTP, ejecuta el grafo y responde |
| Orquestador RAG | LangGraph (`StateGraph`) | Dentro del proceso de la API | — | Ejecuta el pipeline de nodos y persiste conversación |
| Analizador semántico | GLiNER2 (`server:app`) | Contenedor Docker `gliner2_service` | `0.0.0.0:8300` | Clasifica intención y extrae entidades |
| Persistencia de conversaciones | PostgreSQL 16 + `AsyncPostgresSaver` | Contenedor Docker `asistente_postgres` | `0.0.0.0:5434` | Guarda checkpoints/estado por `thread_id` |
| PgBouncer (legacy) | PgBouncer | Contenedor Docker `asistente_pgbouncer` | `0.0.0.0:6432` | Pooler heredado; **no lo usa la app actual** |
| Generación LLM | OCI Generative AI dedicado (Phoenix) | Servicio gestionado OCI | `https://qrobot.pe.inference.generativeai.us-phoenix-1.oci.oraclecloud.com` | Redacta la respuesta final |
| Recuperación semántica | OCI Generative AI Vector Store | Servicio gestionado OCI (región `us-phoenix-1`) | `https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1` | Devuelve chunks relevantes de los documentos indexados |

**Idea clave:** el LLM ya no consulta archivos locales ni Qdrant. La base de conocimiento vive en OCI (bucket → conector → Vector Store) y el chatbot la consulta por API. El backend por defecto es `oci_vector_store` y el fallback a archivos locales está desactivado (`RAG_FALLBACK_LOCAL=false`).

### 1.1 Recursos OCI de la implementación actual (no secretos)

| Recurso | Valor actual |
|---|---|
| Región de la VM | `mx-queretaro-1` |
| Región de Generative AI / Vector Store | `us-phoenix-1` |
| Endpoint de búsqueda Vector Store | `https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1` |
| Vector Store ID | `vs_phx_ce2u4u7911vy657wab4fgzhn5rr18l2nryzu5k70brsebgqq` |
| Namespace Object Storage | `axk1pncficnt` |
| Bucket de documentos | `qrobot-geq-kb-phx` |
| Configuración del LLM dedicado | `/etc/qrobot/phoenix.json` |

Los OCID de compartimento, proyecto, conector y datos de acceso están en `.env`, `/etc/qrobot/phoenix.json` y los documentos de diagnóstico en `pruebasConexionOciRag/`. **No copiar secretos reales a nuevos documentos ni a Git.**

---

## 2. Arquitectura general

### 2.1 Diagrama de componentes

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                              Cliente / Canal                                 │
│  HTTP directo / Swagger / Botmaker (WhatsApp, web) / pruebas con curl       │
└───────────────────────────────────┬──────────────────────────────────────────┘
                                    │ HTTP :8090
                                    ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                        FastAPI  (produccion/migracion_langgraph/api)         │
│  POST /chat, POST /chat/stream, GET /health, /webhook/botmaker/*             │
└───────────────────────────────────┬──────────────────────────────────────────┘
                                    │ run_pipeline()
                                    ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                        LangGraph  (langgraph_core.py)                        │
│                                                                              │
│  session_loader ──► unified_analyzer ──┬──► trivial_handler ──► END          │
│                                         ├──► off_topic_handler ─► END        │
│                                         └──► qdrant_retrieval                │
│                                                    │                         │
│                                                    ▼                         │
│                                            context_builder                   │
│                                                    │                         │
│                                                    ▼                         │
│                                               generator ──► END              │
└───────┬───────────────────────┬──────────────────────────┬───────────────────┘
        │                       │                          │
        │ estado/memoria        │ análisis                  │ generación
        ▼                       ▼                          ▼
┌──────────────────┐   ┌────────────────────┐   ┌─────────────────────────────┐
│ PostgreSQL :5434 │   │ GLiNER2 :8300      │   │ OCI Generative AI Phoenix   │
│ checkpoints por  │   │ intención +        │   │ endpoint dedicado           │
│ thread_id        │   │ entidades          │   │ Instance Principal          │
└──────────────────┘   └────────────────────┘   └─────────────────────────────┘
                                │
                                │ además, retrieval
                                ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                 OCI Generative AI Vector Store (us-phoenix-1)                │
│  POST /20231130/openai/v1/vector_stores/{id}/search                          │
│  Instance Principal + header opc-compartment-id                              │
└──────────────────────────────────────────────────────────────────────────────┘
                                ▲
                                │ sincronización (conector OCI)
┌──────────────────────────────────────────────────────────────────────────────┐
│                 OCI Object Storage: bucket qrobot-geq-kb-phx                  │
│  Documentos Markdown generados desde los 18 trámites canónicos               │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 2.2 Recorrido completo de una consulta

Ejemplo: `"¿Cuáles son los requisitos para dar de alta un vehículo nuevo?"`

1. **Entrada HTTP**: `POST http://localhost:8090/chat` con `{"user_id": "...", "query": "..."}`.
2. **FastAPI** valida el body con `ChatRequest` y llama `run_pipeline(user_id, query)`.
3. **`run_pipeline`** prepara un `initial_state` limpio (resetea campos transitorios para evitar contaminación entre consultas), usa `config={"configurable": {"thread_id": user_id}}` y ejecuta el grafo con el checkpointer de PostgreSQL.
4. **`session_loader_node`** revisa/crea `messages` en el estado persistido, arma `session_context` y detecta `tramite_anterior`.
5. **`unified_analyzer_node`** llama a GLiNER2 (`POST http://localhost:8300/extract_combined`), obtiene intención y entidades, aplica reglas deterministas de keywords/regex/fuzzy, mapea a un trámite (`target_json`) y aspectos (`aspectos_interes`).
6. **Ruteo**: si es saludo/despedida/etc. va a `trivial_handler`; si es fuera de tema va a `off_topic_handler`; si es trámite va a `qdrant_context_retrieval_node` (nombre histórico, hoy es el dispatcher de retrieval).
7. **`qdrant_context_retrieval_node`** usa el backend configurado (`oci_vector_store`) y llama a `POST .../vector_stores/{id}/search` con Instance Principal y `opc-compartment-id`.
8. **`retrieval_oci_vector_store`** normaliza los chunks (título, trámite, aspecto, texto), aplica la lógica de escenarios (`directo`, `multi-trámite`, `global`) y devuelve `qdrant_contexts`.
9. **`context_builder_node`** formatea los contextos y arma el prompt en formato Mistral `[INST]`, respetando `RAG_MAX_CONTEXT_CHARS`.
10. **`generator_node`** envía el prompt al endpoint dedicado de OCI Phoenix con `DedicatedServingMode` y devuelve `response_final` y `tokens_generados`.
11. **`run_pipeline`** arma la respuesta HTTP con `response`, `tokens`, `error` y `metadata` (incluye backend usado, escenario, número de chunks, target, latencias).
12. **Checkpointer**: el estado actualizado queda guardado en PostgreSQL para el `thread_id = user_id`.

### 2.3 Tiempos observados (referencia)

En una consulta real de trámite se observan aproximadamente:

| Etapa | Tiempo típico observado | Comentario |
|---|---|---|
| Router / GLiNER2 | ~6 s | GLiNER2 corre en CPU con 2 workers; es la etapa más pesada junto con el LLM |
| Retrieval OCI Vector Store | ~0.9–1.3 s | Llamada HTTP regional a OCI |
| Context Builder | milisegundos | Procesamiento local |
| Generador OCI Phoenix | ~6 s | Depende del modelo/endpoint y longitud de respuesta |
| **Total percibido** | **~13–15 s** | Se puede optimizar más adelante; por ahora es el comportamiento esperado |

Los saludos/triviales responden en milisegundos porque no llaman a GLiNER2 ni al LLM (aunque la petición sí pasa por el grafo).

---

## 3. Estructura del repositorio

```text
/home/opc/qrobot-qa/
├── delProyecto.txt                     # Inventario inicial (histórico)
├── LEVANTAMIENTO_CHATBOT.md            # Guía operativa de la etapa anterior (parcialmente desactualizada)
├── RAG_OCI_VECTOR_STORE_BUCKET.md      # Diseño/investigación de RAG OCI (histórico)
├── DOCUMENTACION_SISTEMA_CHATBOT.md    # Este documento
├── pruebasConexionOciRag/              # Pruebas y reporte de permisos OCI
│   ├── busquedaConInstancePrincipal.py # Prueba mínima de búsqueda en Vector Store
│   ├── otraPruebaSegunHowToGuide.py    # Borrador alterno (no funcional por sí solo)
│   ├── REPORTE_PERMISOS_OCI_RAG.md     # Reporte enviado al administrador de OCI
│   └── claves.txt                      # IDs de recursos OCI (ignorado por git)
├── produccion/                         # Código y recursos activos
│   ├── migracion_langgraph/            # Aplicación Python del chatbot
│   │   ├── api/                        # FastAPI: main, models, endpoints
│   │   ├── config/settings.py          # Configuración central load_dotenv + dataclass
│   │   ├── nodes/                      # Nodos del grafo LangGraph
│   │   ├── rag/                        # Utilidades de retrieval, contextos, escenarios, índice local
│   │   ├── state/schema.py             # TypedDict PipelineState
│   │   ├── langgraph_core.py           # Construcción del grafo, checkpointer y run_pipeline
│   │   ├── scripts/                    # check_rag.py, prepare_oci_rag_documents.py
│   │   ├── tests/                      # Unitarias y E2E opcional
│   │   ├── logs/                       # uvicorn.log, langgraph.log (ignorados por git)
│   │   ├── .env                        # Configuración real del servidor (ignorado por git)
│   │   ├── .env.example                # Plantilla versionada
│   │   ├── requirements.txt
│   │   ├── RAG_OCI.md                  # Guía específica del backend RAG OCI
│   │   ├── GUIA_OCI_RAG_CONSOLA.md     # Guía operativa de consola OCI (extensa)
│   │   └── DEPLOYMENT_GUIDE.md         # Guía histórica de despliegue (desactualizada)
│   ├── microservicios/
│   │   ├── gliner2_service/            # Dockerfile, docker-compose.yml, server.py
│   │   └── postgres/                   # docker-compose.yml, init.sql, .env
│   ├── models/gliner2-large-v1/        # Pesos/modelo GLiNER2 montados al contenedor (~1.95 GB)
│   ├── tramites/                       # 18 JSON canónicos de trámites (fuente de verdad del contenido)
│   └── oci_rag_documents/              # 18 Markdown + manifest.json generados para OCI
└── produccion-original/                # Copia histórica/backup de etapas anteriores (NO usar en producción)
```

### 3.1 Archivos importantes dentro de `migracion_langgraph`

| Archivo | Responsabilidad |
|---|---|
| `api/main.py` | Crea FastAPI, lifespan que compila el grafo, registra routers y CORS. |
| `api/models.py` | Modelos Pydantic (`ChatRequest`, `ChatResponse`, `HealthResponse`, Botmaker). |
| `api/endpoints/chat.py` | `POST /chat`, alias `/chat/` y `POST /chat/stream`. |
| `api/endpoints/health.py` | `GET /health`. |
| `api/endpoints/botmaker.py` | Webhooks de Botmaker: `sync`, `action` y webhook principal. |
| `config/settings.py` | Lee `.env` con `python-dotenv`, expone `settings`. |
| `state/schema.py` | Define `PipelineState` (TypedDict) con todos los campos del grafo. |
| `langgraph_core.py` | Construye y compila el `StateGraph`, define `get_application`, `get_application_stateless` y `run_pipeline`. |
| `nodes/session_loader_node.py` | Inicializa/lee historial y resumen de sesión. |
| `nodes/router_node.py` | Schema GLiNER2, reglas de negocio, entidades, keywords, fuzzy matching, mapeo a trámite y ruteo. |
| `nodes/handlers_node.py` | Respuestas rápidas para triviales y off-topic (sin LLM). |
| `nodes/qdrant_context_retrieval_node.py` | Dispatcher de backends RAG y manejo de fallback/errores. |
| `nodes/retrieval_oci_vector_store.py` | Cliente del Vector Store OCI, normalización de chunks y escenarios. |
| `nodes/retrieval_local_tramites.py` | Backend alterno local con TF-IDF sobre `produccion/tramites/`. |
| `nodes/retrieval_oci_object_storage.py` | Backend alterno que descarga documentos de un bucket y rankea localmente con TF-IDF. |
| `nodes/api_query_node.py` | Integración con APIs gubernamentales AppQro2 (AES; implementada pero deshabilitada en el ruteo actual). |
| `nodes/pase_caja_node.py` | Flujo conversacional de pase de caja: recolección, confirmación, llamada API, idempotencia y respuesta directa con URL. |
| `integrations/pase_caja_client.py` | Cliente HTTP async (httpx) para login Bearer + `generarPase` de AppQro VHI. |
| `utils/pase_caja_extract.py` | Extracción determinista de placas, `3tc`, intención, confirmación/cancelación y enmascaramiento. |
| `nodes/context_builder_node.py` | Convierte contextos/resultados API en secciones y ensambla el prompt final. |
| `nodes/generator_node.py` | Cliente OCI Generative AI Phoenix con Instance Principal. |
| `rag/contexts.py` | Helpers para normalizar contextos y parsear encabezados de chunks OCI. |
| `rag/scenarios.py` | Mapeo de aspectos, determinación de escenario y selección/balanceo de chunks. |
| `rag/tramites.py` | Renderizado de JSON canónicos a 9 chunks por trámite, carga de documentos/títulos. |
| `rag/text_index.py` | Índice TF-IDF en memoria usando scikit-learn. |
| `scripts/check_rag.py` | CLI de diagnóstico del pipeline/router/retrieval/prompt. |
| `scripts/prepare_oci_rag_documents.py` | Genera Markdown + manifest desde los JSON y opcionalmente los sube al bucket. |

---

## 4. API REST (FastAPI, puerto 8090)

> El contrato HTTP se conserva para no romper integraciones existentes (Botmaker, pruebas, etc.).

### 4.1 Arranque de la aplicación

- `api/main.py` define `lifespan`: al arrancar llama `get_application()` y compila el grafo con `AsyncPostgresSaver`; si PostgreSQL no está disponible, el arranque falla.
- Se sirven routers de `chat`, `health` y `botmaker`.
- CORS está abierto a cualquier origen (`allow_origins=["*"]`) en el código actual; tenerlo presente para producción.

### 4.2 Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/` | Información básica y lista de endpoints. |
| `GET` | `/health` | Estado del servicio y del grafo/checkpointer. |
| `POST` | `/chat` | Chat síncrono. También acepta `/chat/` como alias. |
| `POST` | `/chat/stream` | Respuesta en formato SSE (`text/event-stream`) con un evento `data: {...}` final. |
| `POST` | `/webhook/botmaker` | Webhook principal de Botmaker (ver detalle en sección de Botmaker). |
| `POST` | `/webhook/botmaker/sync` | Variante síncrona simplificada para pruebas/integración. |
| `POST` | `/webhook/botmaker/action` | Acción auxiliar de Botmaker (`ping`, etc.). |

#### `GET /health`

Respuesta esperada:

```json
{
  "status": "healthy",
  "graph_compiled": true,
  "checkpointer_type": "AsyncPostgresSaver",
  "version": "1.0.0-FASE1"
}
```

#### `POST /chat`

Request:

```json
{
  "user_id": "test_oci",
  "query": "¿Cuáles son los requisitos para dar de alta un vehículo nuevo?",
  "metadata": {}
}
```

- `user_id`: default `"anonimo"`; se usa como `thread_id` del checkpointer (historial).
- `query`: obligatorio, mínimo 1 carácter.
- `metadata`: opcional, no se usa actualmente en el pipeline.

Response:

```json
{
  "user_id": "test_oci",
  "response": "Para dar de alta un vehículo nuevo, necesitas...",
  "tokens": 500,
  "error": null,
  "metadata": {
    "scenario": "escenario_1_directo",
    "intent": "tramite",
    "target_json": "veh-alta-nuevo.json",
    "num_contexts": 3,
    "rag_backend": "oci_vector_store",
    "retrieval": {
      "backend": "oci_vector_store",
      "scenario": "escenario_1_directo",
      "num_contexts": 3,
      "raw_items": 10,
      "vector_store_id": "vs_phx_...",
      "target_json": "veh-alta-nuevo.json",
      "confidence": 0.85,
      "ambiguous": false,
      "latency_ms": 1325.7,
      "requested_backend": "oci_vector_store",
      "backend_used": "oci_vector_store",
      "latency_ms_total": 1328.0
    }
  }
}
```

Si ocurre una excepción no controlada en el grafo, `run_pipeline` devuelve `error` con el mensaje y una respuesta genérica de disculpa.

#### `POST /chat/stream`

Mismo body que `/chat`. Devuelve `Content-Type: text/event-stream` con un único evento:

```text
data: {"type":"final","response":"...","tokens":123,"error":null,"metadata":{...}}
```

No hace streaming token por token del LLM; el pipeline corre completo y luego envía el evento final.

#### `GET /`

Devuelve un JSON informativo con nombre, versión y mapa de endpoints (`chat`, `chat_stream`, `botmaker_webhook`, `botmaker_webhook_sync`, `botmaker_action`, `health`, `docs`).

### 4.3 Modelos Pydantic y códigos de error

Modelos en `api/models.py`:

- `HealthResponse(status, graph_compiled, checkpointer_type, version)`
- `ChatRequest(user_id="anonimo", query min_length=1, metadata=None)`
- `ChatResponse(user_id, response, tokens=0, error=None, metadata={})`
- `BotmakerSyncRequest(user_id, query, channel_id=None, metadata=None)`
- `BotmakerActionRequest(user_id, action="ping", payload=None)`

Códigos HTTP:

- `200`: petición procesada (incluso si el pipeline captura un error interno y lo devuelve en `error`).
- `401` + `{"detail":"Token inválido"}`: token de Botmaker inválido en `/webhook/botmaker` (siempre requerido) o en `/webhook/botmaker/sync` (solo si se envía el header).
- `422`: validación Pydantic/FastAPI (por ejemplo `query` vacía/faltante en `/chat`, `user_id`/`query` faltantes en `/webhook/botmaker/sync`, JSON inválido).
- `500`: errores no capturados en endpoints de webhook o fallo de arranque; `/chat` normalmente no devuelve 500 porque `run_pipeline` atrapa excepciones.
- `404`: rutas inexistentes.

Notas de comportamiento:
- `ChatRequest.metadata` se acepta pero **no se pasa** a `run_pipeline`; `channel_id` y `metadata` de Botmaker tampoco se usan.
- `correlation_id` no se genera desde la API; en logs aparece `unknown`.
- `/health` no consulta en vivo PostgreSQL, GLiNER2 ni OCI: solo confirma que `_APP_INSTANCE` fue compilado en el arranque.
- CORS está abierto con `allow_origins=["*"]` y `allow_credentials=True` (combinación riesgosa; el navegador puede rechazar credenciales con `*`). Restringir dominios en producción.

---

## 5. Pipeline LangGraph en detalle

### 5.1 Construcción del grafo (`langgraph_core.py`)

- `_build_graph()` crea `StateGraph(PipelineState)` con nodos y aristas:
  - `session_loader -> unified_analyzer` (fijo)
  - `unified_analyzer -> {trivial, off_topic, tramite, consulta_api}` (condicional con `route_after_unified_analyzer`)
  - `trivial_handler -> END`
  - `off_topic_handler -> END`
  - `api_query -> context_builder` (arista existente, pero el ruteo a `consulta_api` está deshabilitado)
  - `qdrant_retrieval -> context_builder`
  - `context_builder -> generator -> END`
- `get_application()` usa `AsyncPostgresSaver` con `AsyncConnectionPool` a PostgreSQL (`max_size=45`, `autocommit=True`) y ejecuta `await checkpointer.setup()` al primer arranque.
- `get_application_stateless()` compila el grafo sin checkpointer para pruebas/diagnóstico.
- `run_pipeline()` ejecuta `app.ainvoke(initial_state, config={"configurable": {"thread_id": user_id}})`. El `thread_id` es el `user_id`, por lo que **el historial se conserva por usuario** entre peticiones.

### 5.2 Estado compartido (`state/schema.py`)

`PipelineState` es un `TypedDict(total=False)`; los campos más relevantes:

| Grupo | Campos | Uso |
|---|---|---|
| Trazabilidad | `correlation_id` | Logs end-to-end (se genera en el pipeline/API) |
| Entrada | `user_id`, `query_original` | Datos de la petición |
| Salida | `response_final`, `tokens_generados`, `error` | Resultado para FastAPI |
| Sesión | `messages`, `session_context`, `session_id`, `tramite_anterior`, `modalidad_anterior`, `ultimo_aspecto`, `historial_queries` | Memoria conversacional |
| Router/GLiNER | `intent`, `is_trivial`, `categoria`, `tramite`, `tipo_consulta`, `extracted_entities`, `validated_entities`, `needs_clarification` | Resultado del analizador |
| Traducción a trámite | `target_json`, `confidence`, `ambiguous`, `candidate_tramites`, `aspectos_interes` | Decide escenario de retrieval |
| API | `api_query_type`, `placas_filtro`, `api_results`, `api_error`, `api_latency_ms` | Integración AppQro |
| Retrieval | `qdrant_contexts`, `retrieval_scenario`, `qdrant_metadata` | Contexto documental recuperado |
| Prompt | `llm_prompt`, `prompt_metadata` | Entrada al generador |
| Otros | `contexto_json`, `secciones_faltantes`, `normalized_tramite` | Campos de fases previas |

### 5.3 `session_loader_node`

- Si `messages` no existe, lo inicializa a `[]`.
- Si hay historial, arma `session_context` con número de turno, posible nombre del usuario y temas detectados por keywords (`alta`, `baja`, `reemplacamiento`, etc.).
- Detecta `tramite_anterior` con búsqueda de palabras clave en los mensajes del usuario.
- En la práctica, el historial se carga automáticamente desde PostgreSQL por el checkpointer de LangGraph, no por consultas SQL propias.

### 5.4 `unified_analyzer_node` (router)

Este nodo concentra la lógica de entendimiento previa al RAG. Está en `nodes/router_node.py`.

#### a) Schema GLiNER2

`get_unified_schema()` envía a GLiNER2:

- Clasificación multi-etiqueta deshabilitada (`multi_label: false`) con etiquetas:
  - `tramite`: preguntas sobre trámites, costos, requisitos, ubicaciones, adeudos, multas, verificación, etc.
  - `saludo`: saludos y despedidas.
  - `off_topic`: temas no relacionados.
  - `consulta_api`: **comentada/deshabilitada temporalmente** en el schema actual.
- Entidades por categorías:
  - Objetos: `placas_vehiculares`, `licencia_conducir`, `tarjeta_circulacion`.
  - Acciones: `accion_dar_alta`, `accion_dar_baja`, `accion_cambiar_datos`, `accion_reponer`, `accion_verificar`, `accion_pagar`, `accion_consultar`, `accion_agendar_cita`.
  - Modificadores: `vehiculo_nuevo`, `vehiculo_usado`, `modalidad_digital`, `cambio_propietario`.
  - Trámites: `refrendo_tenencia`, `multa_infraccion`, `baja_vehicular`, `comprobante_pago`, `app_qro`.
  - Programas: `programa_bajate`, `programa_regularizate`.
  - Keywords de aspectos: `kw_costo`, `kw_adeudo`, `kw_requisitos`, `kw_ubicacion`, `kw_procedimiento`.
  - Grupos vulnerables: `grupo_vulnerable`.

Umbrales configurables al inicio del archivo:

- `THRESHOLD_SINGLE_LABEL = 0.5` (intención)
- `THRESHOLD_ENTITIES = 0.3` (entidades enviado a GLiNER)
- `CONFIDENCE_THRESHOLD = 0.7` (mínimo para decidir trámite sin ambigüedad)
- `AMBIGUITY_GAP = 0.2` (diferencia mínima entre top-1 y top-2)

#### b) Enriquecimiento determinista

Después de GLiNER2, el router aplica capas de reglas robustas en español:

1. `post_process_entities`: valida formato de placas y descarta placas inválidas.
2. `enhance_with_regex_fallback`: detecta patrones como `bájate`, `regularízate`, `app qro`.
3. `enhance_with_keywords`:
   - Fase 1: búsqueda de palabras clave para aspectos, acciones, trámites y sinónimos coloquiales (`me llamo`, `poner a mi nombre`, `chatarra`, `fotomulta`, etc.).
   - Fase 1.5: fuzzy matching (usa `rapidfuzz` si está instalado o `difflib` como fallback) para tolerar errores tipográficos comunes.
   - Fase 2: desambiguación (por ejemplo, recibo de tenencia vs pagar tenencia).
4. Reglas de intención por regex para saludos, despedidas, agradecimientos y confirmaciones.
5. Sanitización lógica: si se menciona AppQro + "baja", evita confundir con baja fiscal si no se mencionan placas/padrón.

#### c) Mapeo de entidades a trámite (`map_entities_to_tramites`)

- Reglas declarativas `TRAMITE_RULES` (`TramiteRule`: `must_have`, `any_of`, `boost_if`, `block_if`).
- Reglas de **prioridad absoluta**:
  1. `accion_agendar_cita` → `veh-citas-vehiculares.json` (confianza 0.95).
  2. `accion_dar_baja` + contexto App/digital → `veh-gestion-vehiculos-appqro.json` (0.90).
- Scoring base 0.75 + boosts por entidades; luego boosts/penalizaciones por contexto (`multa`, `app_qro`, `regularizate`, `reposicion`).
- Detecta `ambiguous=True` si el top queda debajo de `CONFIDENCE_THRESHOLD` o si el segundo candidato está a menos de `AMBIGUITY_GAP`.
- Salida: `top_tramite`, `confidence`, `candidates`, `ambiguous`, `reason`.

Reglas actuales (`TRAMITE_RULES`):

| `json_file` | Condición principal (`any_of`/`must_have`) | Bloqueos / boosts destacados |
|---|---|---|
| `veh-baja.json` | `baja_vehicular`, `accion_dar_baja`, `programa_bajate` | bloqueado por `accion_dar_alta`; boost placas, usado, requisitos |
| `veh-cambio-propietario.json` | `cambio_propietario`, `accion_cambiar_datos` | bloqueado por alta/baja; boost usado, requisitos, costo |
| `veh-alta-nuevo.json` | `vehiculo_nuevo`, `accion_dar_alta` | bloqueado por usado, baja, cambio, regularízate |
| `veh-alta-usado.json` | `vehiculo_usado`, `accion_dar_alta` | bloqueado por nuevo, baja, cambio, regularízate |
| `veh-verificacion-vehicular.json` | `accion_verificar` (must) | boost placas, ubicación |
| `veh-multas-infracciones.json` | `multa_infraccion` (must) | boost pagar, consultar, placas |
| `veh-refrendo-tenencia.json` | `refrendo_tenencia`, `programa_regularizate` | boost pagar, costo |
| `veh-gestion-vehiculos-appqro.json` | `app_qro`, `modalidad_digital` | boost licencia, tarjeta |
| `veh-reposicion-placas.json` | `placas_vehiculares`, `accion_reponer` | boost requisitos, costo |
| `veh-citas-vehiculares.json` | `accion_agendar_cita` (must) | — |

> Existen 18 trámites en `produccion/tramites/` y `oci_rag_documents/`, pero el mapeo directo actual tiene reglas explícitas para 10 archivos. Trámites como `veh-constancia-no-infraccion`, `veh-seguro-gratuito`, `veh-programa-apoyo-tenencia`, `veh-recibos-comprobantes-pago`, `veh-licencia-digital`, `veh-tarjeta-circulacion-digital` pueden terminar en escenario global/multi o mapearse por palabras clave a otros trámites; si se necesita precisión total, conviene ampliar reglas y probar con consultas reales.

#### d) Aspectos y categoría

- `map_entities_to_aspectos`: convierte `kw_costo -> costo`, `kw_adeudo -> adeudo`, `kw_requisitos -> requisitos`, `kw_ubicacion -> ubicacion`, `kw_procedimiento -> procedimiento`.
- `get_categoria_from_entities`: si hay cualquier marcador vehicular devuelve `"vehicular"`; si no, `"incierto"`.
- Si GLiNER2 falla (timeout/error), hace fallback heurístico con keywords/regex y devuelve igualmente una respuesta (sin tumbar la petición).

#### e) Ruteo (`route_after_unified_analyzer`)

- `saludo`, `saludo_simple`, `despedida`, `agradecimiento`, `confirmacion` → `trivial`.
- `off_topic` → `off_topic`.
- `consulta_api` → **redirigido temporalmente a `tramite`** (API deshabilitada).
- Todo lo demás → `tramite`.

### 5.5 Handlers rápidos (`handlers_node.py`)

- `trivial_handler`: responde con frases predefinidas y aleatorias según intención (saludo, saludo_simple, despedida, agradecimiento, confirmacion, otro). No llama a LLM; devuelve `tokens_generados=0`.
- `off_topic_handler`: redirige al dominio de trámites con frases predefinidas; tampoco llama a LLM.

### 5.6 Dispatcher de retrieval (`qdrant_context_retrieval_node.py`)

Aunque conserva el nombre histórico "qdrant", hoy es un dispatcher:

- `RAG_BACKEND` puede ser: `oci_vector_store` (default), `oci_object_storage`, `local`, `legacy`.
- Valida configuración:
  - `oci_vector_store`: requiere `OCI_VECTOR_STORE_ENABLED=true` y `OCI_VECTOR_STORE_ID` no vacío.
  - `oci_object_storage`: requiere enabled + namespace + bucket.
  - Si falta configuración o falla el backend:
    - con `RAG_FALLBACK_LOCAL=true` usa el backend `local` y marca `fallback_from`/`fallback_reason` en `qdrant_metadata`;
    - con `RAG_FALLBACK_LOCAL=false` (valor actual) devuelve contexto vacío y error en metadata, sin leer archivos locales.
- Además, si el backend no devuelve contextos y `RAG_FALLBACK_LOCAL=true`, intenta el índice local como respaldo.
- Registra en metadata `requested_backend`, `backend_used`, `latency_ms_total`, etc.

### 5.7 Backend principal: OCI Vector Store (`retrieval_oci_vector_store.py`)

1. **Configuración**: lee `/etc/qrobot/phoenix.json` (o `OCI_PHOENIX_CONFIG_PATH`) para `region`/`compartment_id` y aplica overrides de `.env` (`OCI_REGION`, `OCI_COMPARTMENT_ID`). También usa `OCI_VECTOR_STORE_ID`, `OCI_VECTOR_STORE_ENDPOINT`, `OCI_VECTOR_STORE_TOP_K`, `OCI_VECTOR_STORE_TIMEOUT`, `OCI_VECTOR_STORE_USE_FILTERS`.
2. **Autenticación**: `oci.auth.signers.InstancePrincipalsSecurityTokenSigner()` (sin API key). Envía:
   - URL: `POST {endpoint}/vector_stores/{store_id}/search`
   - Header `Content-Type: application/json`
   - Header `opc-compartment-id: {compartment_id}`
   - Firma OCI (`Authorization: Signature ...`) vía `auth=signer`
3. **Payload**:
   ```json
   {
     "query": "texto de la consulta",
     "max_num_results": 10
   }
   ```
   (`max_num_results` se acota entre 1 y 50; si `OCI_VECTOR_STORE_USE_FILTERS=true` y hay `target_json`, puede agregar filtro `{"type":"eq","key":"tramite_id","value":"..."}`; actualmente está en `false` porque los documentos indexados no traen atributos de metadata).
4. **Respuesta** (formato OpenAI-compatible): lista `data[]` con `file_id`, `filename`, `score`, `content[].text`, `attributes`, `additional_properties`. En la implementación actual los `attributes` vienen vacíos.
5. **Normalización** (`rag/contexts.py` + `_normalize_oci_item`):
   - Extrae el texto del chunk.
   - OCI antepone un encabezado al chunk con formato `archivo: Título: aspecto`, por ejemplo:
     `tramites/veh-alta-nuevo.md: Alta de Vehículo Nuevo en el Padrón Vehicular Estatal: requisitos_presencial`
   - `parse_oci_chunk_text` separa ese encabezado y obtiene `titulo` y `aspecto`; el cuerpo limpio se usa como `descripcion/text/content`.
   - Calcula `tramite_id` desde `attributes` o desde el nombre de archivo (`veh-alta-nuevo.md -> veh-alta-nuevo`).
   - **No lee archivos locales**; el título y aspecto salen del propio chunk.
6. **Aspectos y selección**:
   - `aspectos_interes` viene del router; se da un boost de +0.15 si el aspecto del chunk coincide.
   - `select_contexts` en `rag/scenarios.py` decide escenario:
     - `escenario_1_directo`: `target_json` presente, confianza ≥ 0.75 y no ambiguo; filtra chunks del trámite objetivo y devuelve máximo 3.
     - `escenario_2_multitramite`: ambiguo o varios candidatos; balancea hasta 3 chunks por trámite y devuelve máximo 9.
     - `escenario_3_global`: sin target o fallback global; devuelve hasta 5 chunks.
   - El resultado final contiene contextos con `tramite_id`, `nombre_tramite`, `aspecto`, `descripcion`, `text`, `content`, `score`, `source`, `backend="oci_vector_store"`, `file_id`, `attributes`.

### 5.8 Backends alternos (referencia)

#### `local` (`retrieval_local_tramites.py`)

- Lee los 18 JSON de `TRAMITES_DIR`, genera 9 chunks por trámite con `rag/tramites.generate_chunks` y construye un índice TF-IDF con `scikit-learn`.
- Búsqueda por similitud de coseno + boost por aspecto; usa los mismos escenarios de `select_contexts`.
- Solo se usa si se configura explícitamente (`RAG_BACKEND=local`) o si `RAG_FALLBACK_LOCAL=true`. En producción actual **no se usa**.

#### `oci_object_storage` (`retrieval_oci_object_storage.py`)

- Lista objetos de un bucket OCI con Instance Principal, descarga documentos soportados (`.txt`, `.md`, `.json`, `.html`, `.pdf`), extrae texto, divide en chunks y rankea localmente con TF-IDF.
- Tiene caché en memoria con TTL (`OCI_OBJECT_STORAGE_REFRESH_SECONDS`).
- `OCI_OBJECT_STORAGE_ENABLED=false` actualmente; es una alternativa al Vector Store, no el camino principal.

#### `legacy`

- No recupera contexto documental; devuelve `sin_contexto_vectorial`.

### 5.9 `context_builder_node.py`

Responsabilidad única: construir `llm_prompt` a partir de las fuentes disponibles.

- Fuentes posibles: `qdrant_contexts` (RAG), `api_results` (datos de API) y `messages` (memoria).
- La sección de memoria `_build_memory_section` está **deshabilitada explícitamente** (`return None`) porque el formato anterior de historial causaba alucinaciones con Mistral.
- Si no hay ninguna fuente, devuelve un prompt de fallback indicando que no hay información.
- Formatea contextos:
  - `qdrant_direct` (escenario directo): sección `INFORMACIÓN OFICIAL` con aspectos y texto truncado por `per_chunk_limit`.
  - `qdrant_multi`: sección `TRÁMITES POSIBLES` agrupada por trámite (máximo ~150 chars por chunk).
  - `qdrant_global`: sección `OPCIONES RELEVANTES` enumerada.
- `RAG_MAX_CONTEXT_CHARS` (default 6000) limita el tamaño del contexto; el reparto por chunk es aproximadamente `max(300, max_chars / min(num_contexts, 5))`.
- `_assemble_prompt` produce un prompt en formato Mistral `<s>[INST] ... [/INST]` con rol, reglas (responder en español de México, usar solo el contexto oficial, no inventar, máximo 3 párrafos, mostrar URLs tal cual, priorizar datos de API si existen), contexto oficial y pregunta del usuario.
- Salida: `llm_prompt` y `prompt_metadata` (`sources_used`, `scenario`, `num_qdrant_contexts`, `has_api_data`, `has_memory`, `prompt_length`, `fallback`).

### 5.10 `generator_node.py` (OCI Generative AI Phoenix)

- Carga configuración de `/etc/qrobot/phoenix.json` (path override `OCI_PHOENIX_CONFIG_PATH`) y overrides opcionales de `.env`: `OCI_REGION`, `OCI_FQDN`, `OCI_COMPARTMENT_ID`, `OCI_ENDPOINT_ID`, `OCI_MODEL_ID`, `OCI_MAX_TOKENS`, `OCI_TEMPERATURE`.
- Claves del JSON de Phoenix (sin secretos): `region`, `fqdn`, `endpoint_id`, `compartment_id`.
- Crea un singleton de `oci.generative_ai_inference.GenerativeAiInferenceClient` con:
  - `service_endpoint = https://{fqdn}`
  - `signer = InstancePrincipalsSecurityTokenSigner()`
  - `timeout=(10, 60)`, `retry_strategy=NoneRetryStrategy()`
- Construye un `GenericChatRequest` con un único mensaje de usuario que contiene todo el prompt (`api_format=GENERIC`, `max_tokens=OCI_MAX_TOKENS`, `temperature=OCI_TEMPERATURE`, `is_stream=False`).
- Usa `DedicatedServingMode(endpoint_id=...)` si existe `endpoint_id`, o `OnDemandServingMode(model_id=...)` si se configura `OCI_MODEL_ID`.
- Ejecuta la llamada síncrona del SDK dentro de `asyncio.to_thread` para no bloquear el event loop de FastAPI.
- Agrega el mensaje del usuario y la respuesta del asistente a `state["messages"]`.
- Extrae texto de `choices[0].message.content`, tokens de `usage.completion_tokens` (o estima por palabras), y registra `opc-request-id`.
- Errores del SDK se propagan y son capturados por `run_pipeline` (que devuelve error genérico al cliente).

### 5.11 Flujo de Pase de Caja (`pase_caja_node.py`)

Implementado en diciembre de 2026. Es una rama transaccional determinista que **no pasa por GLiNER2, RAG ni LLM** para responder; se activa con `PASE_CAJA_ENABLED=true` (en `.env` del servidor está activo contra el ambiente `-dev` de AppQro VHI; en `.env.example` el default es `false`).

Flujo:

```text
unified_analyzer
  ├─ detecta "pase de caja" por reglas (y pendiente de turnos previos)
  └─ route_after_unified_analyzer -> "pase_caja"
        └─ pase_caja_node
             ├─ collecting: pide placas y luego 3tc (uno a la vez)
             ├─ confirming: muestra resumen enmascarado (placas y 3tc) y espera "sí"/"cancelar"
             ├─ processing: llama PaseCajaClient (login Bearer + generarPase) solo tras confirmación
             ├─ completed: responde con la URL exacta (sin pasar por el LLM)
             └─ failed/cancelled: mensaje controlado y limpieza de datos sensibles
```

Detalles:
- `integrations/pase_caja_client.py`: usa `httpx.AsyncClient` con timeouts separados (`APPQRO_PASE_TIMEOUT`, `APPQRO_PASE_CONNECT_TIMEOUT`), valida configuración fail-closed, normaliza placas/`3tc`, envía `"3tc"` como clave JSON, valida URL `https://`, y clasifica errores (`PaseCajaConfigError`, `PaseCajaTimeoutError`, `PaseCajaAuthError`, `PaseCajaValidationError`, `PaseCajaError`). No registra credenciales, token ni `3tc`.
- `utils/pase_caja_extract.py`: detección de intención (distingue consultas informativas —incluidas “¿dónde puedo pagar?”, “¿cómo generar?”, “¿cuánto cuesta?”— de solicitudes de generación), extracción de placas (con desambiguación por contexto y rechazo de años/falsos positivos), extracción de `3tc` (keywords, `3tc 099`, `termina en 099`, `0 9 9`, respuesta exacta de 3 dígitos cuando hay flujo pendiente, sin confundir dígitos de una placa), confirmación/cancelación y máscaras (`ABC***`, `**9`). También `mask_text_pii` redacta placas/`3tc` en logs e historial.
- Estado en `state/schema.py`: `pase_caja_status`, `pase_caja_placas`, `pase_caja_tres_tc`, `pase_caja_id_usuario`, `pase_caja_missing`, `pase_caja_confirmed`, `pase_caja_url`, `pase_caja_error`, `pase_caja_request_id`, `pase_caja_updated_at`, `pase_caja_last_question`, `pending_action`.
- Persistencia multi-turno: `run_pipeline()` **no resetea** los campos `pase_caja_*` en `initial_state`; el checkpointer PostgreSQL los conserva por `thread_id=user_id`. Al completar/cancelar/fallar o cambiar de tema se limpian; `pase_caja_tres_tc` se limpia siempre tras usarse. TTL de flujo: `APPQRO_PASE_FLOW_TTL_SECONDS=900`.
- Confirmación obligatoria: no se llama a la API hasta recibir `"sí"`/confirmación explícita. Solo se piden placas y `3tc`; no hay opción de factura (siempre se envía `requiere_factura="N"` a la API).
- Idempotencia: caché en memoria con TTL (`APPQRO_PASE_IDEMPOTENCY_TTL=300`) usando hash SHA-256 de `user_id|placas|3tc|id_usuario`, para evitar pases duplicados por doble confirmación/reintento. En múltiples workers habría que moverla a Redis/Postgres.
- Respuesta: determinista, incluye la URL en su propia línea y metadatos `metadata.pase_caja = {status, url, error}` cuando `intent == "pase_caja"`. No se loguean placas completas, `3tc`, credenciales, token ni URL completa; en el historial `messages` se guardan textos redactados (sin URL ni `3tc`). `pase_caja_url` permanece en el estado solo para la respuesta de ese turno y se limpia al iniciar otra consulta.
- Robustez de confirmación: en estado `confirming`, cambios de datos (nueva placa/`3tc`) actualizan datos y vuelven a pedir confirmación sin llamar a la API; “quiero cancelar”/“cancelar”/“no” cancelan. El nodo exige `status == "processing"` y `confirmed is True` para llamar a la API. Idempotencia incluye bloqueo `in_flight` en proceso para evitar llamadas concurrentes duplicadas.
- Errores de API: se traducen a mensajes seguros para el usuario; el detalle sanitizado se registra en logs (`code`, `correlation_id`). Si falla configuración/feature flag, falla cerrado sin llamar a la API.
- Pruebas: `tests/test_pase_caja_extraction.py`, `tests/test_pase_caja_client.py`, `tests/test_pase_caja_node.py`, `tests/test_pase_caja_router.py` (mocks de HTTP, sin llamadas reales en tests).

--- 

## 6. Base de conocimiento y ciclo de actualización RAG

### 6.1 De JSON canónico a Vector Store

```text
produccion/tramites/*.json (18 archivos)
        │
        │ scripts/prepare_oci_rag_documents.py
        ▼
produccion/oci_rag_documents/*.md (18 Markdown) + manifest.json
        │
        │ subida al bucket OCI (script --upload o consola)
        ▼
OCI Object Storage: bucket qrobot-geq-kb-phx (namespace axk1pncficnt)
        │
        │ Vector Store Connector (Data Sync)
        ▼
OCI Generative AI Vector Store (chunks + embeddings gestionados)
        │
        │ POST .../openai/v1/vector_stores/{id}/search
        ▼
Chatbot (Instance Principal)
```

Cada JSON de trámite contiene campos como `tramite_id`, `titulo_tramite`, `info_general` (`descripcion`, `plazo`, `fundamento_legal`), `costo` (`auto`, `moto`, `moneda`), `contacto`, `modalidades` (`presencial`, `web`, `app`), y `casos_especiales` (persona moral, trámite por terceros, vehículo importado, arrendamiento, placas de discapacidad, etc.).

`generate_chunks()` produce 9 chunks por trámite:

1. `descripcion`
2. `costo`
3. `contacto`
4. `requisitos_presencial`
5. `pasos_presencial`
6. `ubicaciones`
7. `modalidad_web`
8. `modalidad_app`
9. `casos_especiales`

Cada chunk incluye `tramite_id`, `nombre_tramite`, `aspecto`, `descripcion`, `text`, `content`.

El script `prepare_oci_rag_documents.py` convierte cada trámite en Markdown con encabezados `# Título` y `## aspecto`, y genera `manifest.json` con el detalle de chunks. Ese formato es el que OCI indexa y devuelve con el encabezado `archivo: título: aspecto`.

### 6.2 Cómo actualizar un trámite

1. Editar el JSON en `produccion/tramites/<archivo>.json`.
2. Regenerar documentos:
   ```bash
   cd /home/opc/qrobot-qa/produccion/migracion_langgraph
   /opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py
   ```
3. Subir los `.md` al bucket:
   - Opción automatizada (si la VM tiene permisos de escritura en el bucket):
     ```bash
     /opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py --upload
     ```
   - O hacerlo manualmente desde la consola OCI → Object Storage → bucket `qrobot-geq-kb-phx`.
4. En la consola OCI, abrir el Vector Store → **Data sync connectors** → ejecutar **Perform Data Sync** (el conector no se dispara automáticamente al subir archivos).
5. Esperar a que la sincronización termine y los archivos queden `completed`.
6. Probar sin tocar el puerto 8090:
   ```bash
   /opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py --no-generator "requisitos para alta de vehículo"
   ```

> **Nota:** la búsqueda semántica desde la consola OCI (`Try semantic search`) fue la que confirmó que el contenido estaba bien indexado cuando el servidor aún no tenía permisos.

---

## 7. Integración con OCI y IAM

### 7.1 Autenticación: Instance Principal

La VM no guarda API keys de OCI para el chatbot. Usa el **Instance Principal** del cómputo `qrobot-geq-app01-qro` (hostname `qrobotapp01`), obtenido desde el servicio de metadatos `169.254.169.254`. `oci.auth.signers.InstancePrincipalsSecurityTokenSigner()` genera la firma de cada petición.

Para el LLM dedicado se lee `/etc/qrobot/phoenix.json` (propiedad de root, 333 bytes aprox.) con:

```json
{
  "region": "us-phoenix-1",
  "fqdn": "qrobot.pe.inference.generativeai.us-phoenix-1.oci.oraclecloud.com",
  "endpoint_id": "ocid1.generativeaiendpoint...",
  "compartment_id": "ocid1.compartment..."
}
```

El endpoint dedicado de chat **no sirve** para Vector Store (devuelve 404/`Path doesn't map...`); para Vector Store se usa el endpoint regional de inferencia:
`https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1`.

### 7.2 Permisos IAM necesarios

El Dynamic Group de la VM debe contener la instancia y contar con policies equivalentes a:

```text
allow dynamic-group <DG_VM> to use generative-ai-family in compartment <COMPARTIMENTO>
allow dynamic-group <DG_VM> to read buckets in compartment <COMPARTIMENTO>
allow dynamic-group <DG_VM> to read objects in compartment <COMPARTIMENTO>
where target.bucket.name = 'qrobot-geq-kb-phx'
```

Además, el conector del Vector Store necesita permiso de lectura sobre el bucket (principal `generativeaivectorconnector`). En el servidor, las pruebas de diagnóstico están en `pruebasConexionOciRag/`; el reporte de permisos está en `pruebasConexionOciRag/REPORTE_PERMISOS_OCI_RAG.md`.

> **Estado verificado:** desde la VM la Instance Principal **no puede listar IAM** (`iam policy list` / `iam dynamic-group list` devuelven `404 NotAuthorizedOrNotFound`), así que los nombres exactos de policies/dynamic group no se pueden inspeccionar localmente. Lo que sí está demostrado en funcionamiento es: chat contra el endpoint dedicado Phoenix y búsqueda contra el Vector Store. Ante un fallo nuevo de autorización, pedir al administrador que valide el Dynamic Group y las policies anteriores.

Errores típicos de IAM:
- `404 NotAuthorizedOrNotFound` / `Authorization failed or requested resource not found`: falta policy, recurso en otro compartimento/región o ID incorrecto.
- `401` al usar `Authorization: Bearer ...` sin API key válida: el endpoint OpenAI-compatible espera API key o firma IAM de Instance Principal; la VM usa firma IAM.
- `BucketNotFound` / `NamespaceNotFound`: bucket inexistente/otra región o falta permiso `read buckets/objects`.
- Esperar propagación de policies tras aplicarlas.

### 7.3 Herramientas de diagnóstico OCI

- `/usr/local/bin/qrobot-oci`: wrapper que exporta `OCI_CLI_AUTH=instance_principal`, `OCI_CLI_REGION=us-phoenix-1` y ejecuta `/opt/qrobot/venv/bin/oci`.
  - `qrobot-oci os ns get`
  - `qrobot-oci generative-ai ...`
- `/usr/local/bin/qrobot-phoenix`: CLI de operación del LLM dedicado (doctor/chat/check).
- Prueba directa de Vector Store:
  ```bash
  cd /home/opc/qrobot-qa/pruebasConexionOciRag
  OCI_VECTOR_STORE_ENDPOINT="https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1" \
  VECTOR_STORE_ID="<vector-store-id>" \
  COMPARTMENT_ID="<compartment-ocid>" \
  /opt/qrobot/conda/opc/envs/asistente-uia/bin/python busquedaConInstancePrincipal.py
  ```

---

## 8. Configuración y variables de entorno

La configuración se carga en `config/settings.py` con `load_dotenv()`. El archivo real es `produccion/migracion_langgraph/.env` (ignorado por Git); la plantilla versionada es `.env.example`.

### 8.1 Variables principales

| Variable | Default en código | Uso actual / notas |
|---|---|---|
| `DB_HOST` | `localhost` | Host de PostgreSQL |
| `DB_PORT` | `5434` | Puerto directo de PostgreSQL (no PgBouncer) |
| `DB_NAME` | `asistente_qro` | Base de datos |
| `DB_USER` | `uia_dev2` | Usuario |
| `DB_PASS` | `changeme` | Contraseña (en servidor debe coincidir con Postgres) |
| `GLINER2_URL` | `http://localhost:8300` | Servicio GLiNER2 |
| `GLINER2_TIMEOUT` | `30` | Timeout de extracción |
| `RAG_BACKEND` | `oci_vector_store` | Backend RAG activo (`oci_vector_store`, `local`, `oci_object_storage`, `legacy`) |
| `RAG_TOP_K` | `5` | Top-K usado por backends local/object storage |
| `RAG_MAX_CONTEXT_CHARS` | `6000` | Límite de contexto en prompt |
| `RAG_FALLBACK_LOCAL` | `false` | Si es `true`, cae a archivos locales cuando falla/vacío OCI; en producción está desactivado |
| `OCI_VECTOR_STORE_ENABLED` | `true` | Habilita backend Vector Store |
| `OCI_VECTOR_STORE_ID` | vacío | ID `vs_phx_...` del Vector Store |
| `OCI_VECTOR_STORE_ENDPOINT` | endpoint Phoenix `/20231130/openai/v1` | URL base de búsqueda |
| `OCI_VECTOR_STORE_TOP_K` | `10` | Número de chunks solicitados a OCI (1–50) |
| `OCI_VECTOR_STORE_TIMEOUT` | `30` | Timeout de búsqueda |
| `OCI_VECTOR_STORE_USE_FILTERS` | `false` | Filtros por metadata; no usar si los docs no tienen attributes |
| `OCI_REGION` | vacío | Override de región (actualmente `us-phoenix-1`) |
| `OCI_COMPARTMENT_ID` | vacío | Override de compartimento (actualmente el del proyecto) |
| `OCI_PHOENIX_CONFIG_PATH` | `/etc/qrobot/phoenix.json` | Configuración del endpoint dedicado |
| `OCI_FQDN` / `OCI_ENDPOINT_ID` / `OCI_MODEL_ID` | vacío | Overrides opcionales del LLM dedicado/on-demand |
| `OCI_MAX_TOKENS` | `500` | Máximo de tokens de respuesta |
| `OCI_TEMPERATURE` | `0.2` | Temperatura del LLM |
| `OCI_OBJECT_STORAGE_ENABLED` | `false` | Backend alterno bucket |
| `OCI_OBJECT_STORAGE_NAMESPACE` | vacío (ejemplo: `axk1pncficnt`) | Namespace Object Storage |
| `OCI_OBJECT_STORAGE_BUCKET` | vacío | Bucket para backend alterno |
| `OCI_OBJECT_STORAGE_PREFIX` | vacío | Prefijo/carpeta |
| `OCI_OBJECT_STORAGE_REGION` | `us-phoenix-1` | Región Object Storage |
| `OCI_OBJECT_STORAGE_REFRESH_SECONDS` | `300` | TTL de caché del índice local |
| `OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES` | `20971520` | Tamaño máximo de objeto a descargar |
| `TRAMITES_DIR` | `produccion/tramites` | Solo backend `local` y scripts de generación; no se usa con Vector Store |
| `APPQRO_*` | ver `settings.py` | AppQro2 AES (implementada pero deshabilitada en ruteo; placeholders en `.env`) |
| `PASE_CAJA_ENABLED` | `false` | Habilita el flujo conversacional de pase de caja (en `.env` del servidor: `true`) |
| `APPQRO_PASE_TOKEN_URL` / `APPQRO_GENERAR_PASE_URL` | vacío | URLs del login Bearer y `generarPase` de AppQro VHI |
| `APPQRO_PASE_USER` / `APPQRO_PASE_PASS` | vacío | Credenciales de AppQro VHI; deben vivir solo en `.env`/secretos (sin defaults) |
| `APPQRO_ID_USUARIO` | `STI-CHAT-BOT-WS` | Identificador de consumidor enviado a `generarPase` |
| `APPQRO_PASE_TIMEOUT` / `APPQRO_PASE_CONNECT_TIMEOUT` | `15` / `3.0` | Timeouts de lectura/escritura y conexión del cliente pase de caja |
| `APPQRO_PASE_IDEMPOTENCY_TTL` | `300` | TTL de caché de idempotencia (segundos) |
| `APPQRO_PASE_FLOW_TTL_SECONDS` | `900` | TTL de flujo pendiente multi-turno (segundos) |
| `BOTMAKER_*` / `WEBHOOK_TOKEN` / `BM_WEBHOOK_TOKEN` | ver `settings.py`/`.env` | Integración Botmaker (secretos ahora sin defaults en settings) |
| `QDRANT_URL` / `GENERATOR_URL` / `JINA_URL` / `CANARY_STT_URL` | valores legacy | Referencias históricas; no participan en el flujo actual (el generador es OCI Phoenix) |

> **Seguridad:** se eliminaron los defaults hardcodeados de credenciales sensibles en `config/settings.py` (`APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV`, `BM_WEBHOOK_TOKEN`); ahora deben venir de `.env`/secretos. El `.env` real fue actualizado con las variables de pase de caja y se cambió a permisos `600`. `.env.example` quedó con placeholders (sin el token real de Botmaker). No versionar `.env`, rotar credenciales si el repo se compartió y preferir gestor de secretos.

### 8.2 `.env` actual del servidor (resumen sin secretos)

- PostgreSQL apuntando a `localhost:5434`.
- `RAG_BACKEND=oci_vector_store`, `OCI_VECTOR_STORE_ENABLED=true`, `RAG_FALLBACK_LOCAL=false`.
- `OCI_VECTOR_STORE_ID` con el ID del Vector Store actual.
- `OCI_VECTOR_STORE_ENDPOINT` regional Phoenix.
- `OCI_REGION=us-phoenix-1` y `OCI_COMPARTMENT_ID` del proyecto.
- `OCI_OBJECT_STORAGE_ENABLED=false`, `OCI_OBJECT_STORAGE_NAMESPACE=axk1pncficnt` y `OCI_OBJECT_STORAGE_BUCKET` vacío.
- `GLINER2_URL=http://localhost:8300`, `GLINER2_TIMEOUT` no está en `.env` (toma default 30 s de `settings.py`).
- Variables de Phoenix que no están en `.env` y toman default: `OCI_PHOENIX_CONFIG_PATH=/etc/qrobot/phoenix.json`, `OCI_MAX_TOKENS=500`, `OCI_TEMPERATURE=0.2`.
- **Pase de caja:** `PASE_CAJA_ENABLED=true`, URLs `APPQRO_PASE_TOKEN_URL`/`APPQRO_GENERAR_PASE_URL` apuntando al ambiente `-dev` de AppQro VHI, credenciales `APPQRO_PASE_USER`/`APPQRO_PASE_PASS` tomadas del script de ejemplo (rotar), `APPQRO_ID_USUARIO=STI-CHAT-BOT-WS`, timeouts/TTL configurados. La API siempre recibe `requiere_factura="N"` (no se ofrece opción de factura al usuario). **Confirmar URLs/credenciales productivas antes de salir a producción.**
- **Placeholders pendientes para AppQro2/Botmaker:** en el `.env` actual `APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV`, `BOTMAKER_TOKEN`, `WEBHOOK_TOKEN` siguen como placeholders; en particular `APPQRO_AES_KEY`/`APPQRO_AES_IV` no son hexadecimales de 32 caracteres, por lo que `AESEncryptor` lanzaría `ValueError` si se intentara usar AppQro2 hoy. `BM_WEBHOOK_TOKEN` sí tiene valor real.
- **Permisos de archivos:** el `.env` del chatbot se ajustó a `600`; el `.env` de postgres y `/etc/qrobot/phoenix.json` siguen en `644` (conviene endurecerlos y considerar rotación de secretos).
- **`settings.py` se evalúa al importar:** cualquier cambio en `.env` requiere reiniciar el proceso de uvicorn (no hay recarga automática).
- **`init.sql` no se re-ejecuta** si el volumen de PostgreSQL ya existe; los cambios de esquema requieren migración manual y respaldo previo.

---

## 9. Botmaker y canales externos

La integración actual está en `api/endpoints/botmaker.py` (router con prefijo `/webhook`). Es una base funcional mínima de webhooks; **no hay cliente saliente implementado** para responder a Botmaker por su API (aunque existen variables `BOTMAKER_TOKEN`/`BOTMAKER_API_URL` en settings).

| Endpoint | Body / headers | Comportamiento |
|---|---|---|
| `POST /webhook/botmaker` | Header `auth-bm-token` obligatorio (debe coincidir con `BM_WEBHOOK_TOKEN`); body JSON libre | Valida token (401 si falla). Extrae `user_id` de `user_id` o `contactId` (default `"botmaker"`) y `query` de `query` o `text`. Si hay query, agenda `run_pipeline` en `BackgroundTasks` y responde `{"status":"ok"}` inmediatamente. **No devuelve la respuesta del bot en este endpoint**; sirve para webhooks asíncronos. |
| `POST /webhook/botmaker/sync` | Header `auth-bm-token` opcional; body `BotmakerSyncRequest` (`user_id`, `query`, `channel_id`, `metadata`) | Si se envía `auth-bm-token`, lo valida contra `BM_WEBHOOK_TOKEN` (401 si no coincide); si se omite, no rechaza. Ejecuta `run_pipeline` síncrono y devuelve `{status, user_id, response, tokens, error, metadata}`. Útil para pruebas. |
| `POST /webhook/botmaker/action` | Body `BotmakerActionRequest` (`user_id`, `action` default `"ping"`, `payload`) | Responde `{"status":"ok","user_id":...,"action":...}`. Sin autenticación y sin efecto lateral actualmente. |

Notas para mantenimiento:
- El identificador de conversación que llega de Botmaker se usa como `user_id` y por lo tanto como `thread_id` del checkpointer. Si Botmaker manda contactos distintos con el mismo id (o todos caen en `"botmaker"`), compartirán historial.
- Para cerrar el flujo real con Botmaker habría que implementar el envío de la respuesta al canal (API de Botmaker) o ajustar el contrato del webhook según cómo Botmaker espere la respuesta síncrona/asíncrona.
- La implementación actual no soporta el payload nativo de Botmaker (`messages`, `chat`, `fromCustomer`, adjuntos/caption), solo JSON plano `user_id/contactId` + `query/text`.
- `BOTMAKER_TOKEN`, `BOTMAKER_API_URL` y `WHATSAPP_CHANNEL` existen en settings pero **no se usan** en la implementación activa.
- `produccion-original/migracion_langgraph/api/endpoints/botmaker.py` contiene una versión de referencia más completa (cliente Botmaker `POST {BOTMAKER_API_URL}/chats-actions/send-messages` con header `access-token`, `trigger-intent`, parsing de payload nativo, auth `auth-bm-token` y `Authorization: Bearer`, apertura/cierre de chat, sesión `bm_<telefono>`). Puede usarse como punto de partida si se decide completar la integración, pero **no está activa**.
- `BM_WEBHOOK_TOKEN` está hardcodeado como default en `config/settings.py` y `.env.example` contiene un token real; rotarlo y moverlo solo a variables de entorno. Comparar tokens con `hmac.compare_digest` en una futura mejora.
- Revisar los tokens reales en `.env`; no hardcodearlos.

---

## 10. Integración con APIs gubernamentales (AppQro)

> **Estado actual:** hay dos integraciones distintas:
> - **Pase de caja (AppQro VHI, JWT/Bearer):** implementado y activo vía `pase_caja_node` (ver sección 5.11).
> - **AppQro2 (AES, vehículos/adeudos/recibos/fotomultas):** el cliente `api_query_node.py` existe, pero sigue deshabilitado en el ruteo (sección 10.1–10.5).

El archivo `nodes/api_query_node.py` (1100 líneas) contiene una integración bastante completa con las APIs externas de AppQro2, **pero está deshabilitada en el ruteo actual**. Está migrada de un backend anterior (`assistant/api_service.py`).

### 10.1 Cifrado AES

- Clase `AESEncryptor`: AES-CBC de 128 bits con padding PKCS7; key e IV en hexadecimal desde `APPQRO_AES_KEY` y `APPQRO_AES_IV`.
- Flujo de cifrado: texto → Base64 → padding PKCS7 → AES-CBC → Base64.
- Los headers `User` y `Password` se envían cifrados; en el body JSON los campos (`dataa`, `datab`, `datac`, etc.) se cifran individualmente y las respuestas se descifran campo a campo.
- `APPQRO_USER`, `APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV` deben venir de `.env`; en `settings.py` hay valores por defecto heredados que no deberían usarse en producción sin rotarlos.

### 10.2 Cliente `AppQroAPIClient`

- Base URL: `settings.APPQRO_BASE_URL`, default `https://appqro2.queretaro.gob.mx/index.php/external`.
- Timeout: `settings.APPQRO_TIMEOUT` (default 30 s).
- Métodos individuales (8 endpoints base):
  - `obtener_info_usuario(email, telefono)` → `POST /citizen-info`
  - `obtener_vehiculos(user_id)` → `POST /vehicles` (dependencia de los orquestadores)
  - `obtener_info_vehiculo(user_id, placa)` → `POST /info-vehicle`
  - `obtener_adeudo(user_id, placa)` → `POST /get-adeudo-tenencia`
  - `obtener_adeudos_verificacion(user_id, placa)` → `POST /get-adeudo/verifications`
  - `obtener_poliza_seguro(user_id, placa)` → `POST /get-policy/vehicle`
  - `obtener_recibos_pago(user_id, placa)` → `POST /get-receipts/vehicle`
  - `obtener_fotomultas(user_id, placa)` → `POST /get-fotomultas`
- Orquestadores complejos:
  - `obtener_info_completa(user_id, placas_filtro=None)`: vehículos + adeudos de tenencia + adeudos de verificación (y datos asociados).
  - `obtener_recibos_ordenados(user_id, compact=True)`: recibos clasificados/ordenados por tipo.
  - `obtener_fotomultas_usuario(user_id, modo="auto", compact=True)`: fotomultas por todas las placas del usuario, con lista plana en modo compacto.
- Helpers de normalización de tipos (`_to_int`, `_to_float`, `_to_bool`, `_clean_str`, `_coerce_date`, etc.) y normalización de fotomultas (`_normalizar_fm_item`: folio/monto/fechas/motivo/evidencia, etc.).

### 10.3 Nodo `api_query_node`

- Inputs del estado: `user_id` (se usa como ID de usuario en AppQro) y `api_query_type`.
- Tipos soportados y salida de cada uno:
  - `info_completa` → `obtener_info_completa(user_id, placas_filtro=None)`: devuelve `{success, error, vehiculos: [...], adeudos: {PLACA: {pending, total, status}}, adeudos_detalle: {PLACA: {tenencia: {...}, verificacion: {...}}}}`. Hace 1 llamada a `/vehicles` + 2 llamadas por cada placa (tenencia y verificación), capturando errores por placa sin abortar todo.
  - `recibos` → `obtener_recibos_ordenados(user_id, compact=True)`: devuelve `{ok, recibos: [{pl, yr, fec, tipo, conc, url}]}` ordenados por año/fecha/concepto; `tipo` se clasifica como `refrendo`, `tenencia` u `otro`.
  - `fotomultas` → `obtener_fotomultas_usuario(user_id=user_id, modo="auto", compact=True)`: obtiene placas del usuario y consulta `/get-fotomultas` por placa; devuelve `{ok, fotomultas: [...]}` (lista plana) o `{ok, por_placa: {...}}` si `compact=False`.
  - `vehiculos` → `obtener_vehiculos(user_id)`: devuelve el `dataa` crudo (lista de vehículos con placa, marca, modelo, año, color, tipo, sublínea, tipo_usuario, fecha_registro).
  - Cualquier otro valor (incluido `adeudo_placa`, que sí está declarado en `PipelineState`) devuelve `api_error="Tipo de consulta no soportado: ..."`.
- No usa `state["placas_filtro"]` (aunque existe en el estado) ni hay flujo para resolver `user_id` AppQro desde teléfono/email/contacto de Botmaker; `obtener_info_usuario` está implementado pero no se usa.
- Outputs al estado: `api_results`, `api_error`, `api_latency_ms`.
- El `context_builder` ya tiene `_build_api_section` que formatea `api_results` con claves esperadas top-level `adeudos`, `multas` (`items`, `total`) y `verificacion` (`estatus`, `ultima_fecha`), y las coloca como sección prioritaria `DATOS ACTUALIZADOS` (`api_data`) antes del contexto RAG. **Está desalineado** con la salida real de los orquestadores: `info_completa` trae `vehiculos`/`adeudos_detalle` y no `multas`/`verificacion`; `recibos` trae `recibos`; `fotomultas` trae `fotomultas`. Solo `adeudos` coincide parcialmente. Además `api_error` solo se loguea como warning y no se inyecta al prompt.

### 10.4 Consideraciones técnicas antes de activar AppQro

- **Cifrado y errores:** las respuestas se descifran de forma defensiva con varios `try/except` amplios; `requests` no llama `raise_for_status()`, por lo que errores HTTP con cuerpo JSON podrían pasar como datos. Varios fallos de descifrado se silencian (`pass`).
- **Bloqueo del event loop:** `api_query_node` es `async def` pero usa `requests` síncrono dentro; las consultas secuenciales (`1 + 2N` llamadas, timeout 30 s cada una) pueden bloquear FastAPI y tardar mucho con varios vehículos. No hay reintentos, circuit breaker ni límite de vehículos.
- **Instanciación fuera del `try`:** `client = AppQroAPIClient()` se ejecuta antes del bloque `try`; si `APPQRO_AES_KEY`/`IV` son inválidos (como los placeholders actuales), la excepción no se convierte en `api_error` controlado.
- **Seguridad/PII:** se registra `user_id` en logs; las consultas devuelven datos personales/vehiculares. Definir política de logs, retención y autorización antes de exponer esta función.

### 10.5 Estado actual y pasos para habilitarla

- En `router_node.get_unified_schema()` la etiqueta `consulta_api` está comentada (`# "consulta_api": DESHABILITADO temporalmente`).
- En `route_after_unified_analyzer()` si `intent == "consulta_api"` se registra un log y se devuelve `"tramite"`.
- `unified_analyzer_node` nunca asigna `api_query_type`; `run_pipeline` lo resetea a `None` en cada consulta.
- Por lo tanto hoy las consultas de adeudos/multas/recibos se resuelven con el RAG documental del Vector Store, no con datos en vivo de AppQro.
- Para activarla: (1) validar credenciales/red reales con un `user_id` de prueba; (2) probar `api_query_node` aislado; (3) reactivar la etiqueta en el schema GLiNER2 y reglas para determinar `api_query_type`; (4) quitar el redirect en el router y verificar que la ruta `consulta_api -> api_query` sea alcanzable; (5) resolver la identidad AppQro (de dónde sale el `user_id` real); (6) adaptar `context_builder._build_api_section` a la estructura real y decidir si se combinan RAG + API o si la API sustituye al RAG; (7) ejecutar llamadas en `asyncio.to_thread` o cliente async, agregar timeouts/reintentos/tests; (8) revisar seguridad/PII.

---

## 11. Microservicio GLiNER2 (puerto 8300)

### 11.1 Contenedor e imagen

- Directorio: `produccion/microservicios/gliner2_service`.
- `Dockerfile`: parte de `pytorch/pytorch:2.4.0-cuda12.1-cudnn8-runtime`, instala `curl`, `transformers==4.44.2` y `requirements.txt` (`gliner2`, `fastapi`, `uvicorn[standard]`, `pydantic`, `torch`), copia `server.py`.
- `docker-compose.yml`: contenedor `gliner2_service`, puerto `8300:8300`, `restart: unless-stopped`, healthcheck `curl -f http://localhost:8300/health` (cada 30 s, start period 120 s), monta `produccion/models/gliner2-large-v1` en `/app/models/gliner2-large-v1:ro`.
- `CMD`: `uvicorn server:app --host 0.0.0.0 --port 8300 --workers 2`.
- En el servidor actual **no hay GPU**: `torch.cuda.is_available()` es `false`, `device="cpu"`, por eso la inferencia es lenta (~5.6–6.0 s por consulta). El modelo pesa ~1.9 GB en disco (`model.safetensors` ~1.95 GB) y los 2 workers consumen ~4.9 GiB de RAM en total (observado ~2.4–2.5 GB RSS por worker), ~32% de la RAM del servidor.
- La imagen local `gliner2_service-gliner2:latest` pesa ~12.3 GB en disco porque parte de una base CUDA 12.1 aunque la VM sea solo CPU; `gliner2` y `torch` no están pinneados en `requirements.txt` (en contenedor quedaron `gliner2 2.2.0`, `torch 2.4.0`).
- **Nota de código:** `server.py` define `CombinedRequest` dos veces y declara `/extract_combined` después del bloque `if __name__ == "__main__": uvicorn.run(...)`. Funciona con `uvicorn server:app` (como en Docker), pero **no** con `python server.py`. Conviene limpiarlo en una futura edición.

### 11.2 Carga del modelo

Al evento `startup`, `server.py`:
1. Detecta `cuda` o `cpu`.
2. Importa `from gliner2 import GLiNER2`.
3. Carga `GLiNER2.from_pretrained("/app/models/gliner2-large-v1")` y lo mueve al dispositivo.
4. Si falla, lanza excepción y el worker no queda sano (`/health` responde `unhealthy` o el contenedor reinicia).

### 11.3 Endpoints HTTP

| Método | Ruta | Request | Response |
|---|---|---|---|
| `GET` | `/` | — | Servicio, versión, modelo, device, endpoints |
| `GET` | `/health` | — | `{status, model, model_path, device, cuda_available, gpu_name, default_entity_types}` |
| `POST` | `/extract_entities` | `text` (str o lista), `entity_types` opcional, `threshold` (0.5), `batch_size` opcional | `{result: {entities: ...}, latency_ms, device, count}`; si es lista usa `model.batch_extract_entities` |
| `POST` | `/extract` | Igual que `/extract_entities` | Alias legacy; redirige internamente |
| `POST` | `/classify` | `text`, `tasks[]` con `{name, labels, multi_label, threshold}`, `include_confidence` | `{result, latency_ms, device, tasks_count}` |
| `POST` | `/extract_combined` | `text`, `schema` (con `entities` y `classifications`), `threshold` (0.3), `include_confidence` | `{result, latency_ms, device, tasks: {entities, classifications}}` |

`DEFAULT_ENTITY_TYPES` del servicio (para `/extract_entities`): `persona`, `placa`, `vehiculo_marca`, `vehiculo_modelo`, `tramite`, `folio`, `curp`, `vin`, `numero_motor`, `rfc`, `telefono`, `email`, `fecha`, `lugar`, `documento`.

El chatbot usa **solo `/extract_combined`** desde `router_node.unified_analyzer_node`, con:
```json
{
  "text": "<query del usuario>",
  "schema": {
    "classifications": [
      {"name": "intencion", "labels": {"tramite": "...", "saludo": "...", "off_topic": "..."}, "multi_label": false, "threshold": 0.5}
    ],
    "entities": {"placas_vehiculares": "...", "...": "..."}
  },
  "threshold": 0.3,
  "include_confidence": true
}
```
El resultado esperado es `result.intencion.label/confidence` y `result.entities.<tipo>[].text/confidence`.

### 11.4 Operación y fallas

```bash
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service
sudo docker compose up -d --no-build     # si la imagen ya existe
# Reconstruir si cambió Dockerfile/server.py/requirements:
sudo docker compose up -d --build
sudo docker ps --filter name=gliner2_service
curl -sS http://localhost:8300/health
sudo docker logs --tail 100 gliner2_service
```

- Arranque inicial puede tardar ~1–2 minutos mientras carga el modelo (cada worker ~12–35 s; healthcheck `start_period=120s`).
- `/health` devuelve HTTP 200 con `status:"unhealthy"` si el modelo aún no cargó (no usa 503); `503 {"detail":"Model not loaded"}` en endpoints de inferencia.
- Si se queda sin memoria, Docker puede matar/reiniciar el contenedor; revisar `free -h`, `sudo docker stats --no-stream gliner2_service` y logs. No incrementar `--workers` ni réplicas sin revisar RAM (hay ~6.8 GiB disponibles con todo corriendo).
- Si GLiNER2 no responde, el router entra a fallback heurístico (`enhance_with_keywords` + reglas), pero el ruteo puede ser menos preciso.
- El modelo montado es `microsoft/deberta-v3-large` como encoder (24 capas, hidden 1024, 16 heads, `max_position_embeddings=512`, `float32`) con `model_type: extractor`, `counting_layer: count_lstm`, `max_width: 8`.

---

## 12. PostgreSQL y persistencia

### 12.1 Contenedores

- `asistente_postgres`: imagen `postgres:16-alpine`, puerto host `5434 -> 5432`, healthcheck `pg_isready`, `restart: unless-stopped`, red Docker `asistente_network`, volumen persistente `postgres_data` montado en `/var/lib/postgresql/data`.
- `asistente_pgbouncer`: imagen `edoburu/pgbouncer:latest`, puerto `6432 -> 5432`, modo `transaction`, `MAX_CLIENT_CONN=200`, `DEFAULT_POOL_SIZE=25`, depende de Postgres healthy. **La app no lo usa** (se intentó y hubo incompatibilidad de autenticación md5 vs scram-sha-256 con Postgres 16); se conserva como legado.
- `init.sql` se monta en `/docker-entrypoint-initdb.d/01-init.sql` (solo se ejecuta al inicializar un volumen vacío).

### 12.2 Tablas

Tablas de negocio definidas en `init.sql`:

| Tabla | Propósito / columnas principales |
|---|---|
| `user_context` | Contexto por usuario: `user_id` PK, `user_name`, `tramite_actual`, `tramite_anterior`, `modalidad_actual`, `ultimo_aspecto`, `ultimas_queries` JSONB, `vehiculo_foco` JSONB, `usuario_info` JSONB, `updated_at` (trigger de actualización automática). |
| `sessions` | Sesiones: `session_id` UUID PK, `user_id`, `started_at`, `ended_at`, `messages_count`, `total_latency_ms`, `categoria`. |
| `queries` | Mensajes/procesamiento: `query_id`, `session_id` FK, `role` (`user`/`assistant`), `content`, `intent`, `intent_confidence`, latencias por servicio (`jina_latency_ms`, `qwen_*`, `mistral_latency_ms`, `total_latency_ms`), `used_api`, `response_tokens`. |
| `api_calls` | Llamadas a APIs externas: `call_id`, `query_id` FK, `session_id`, `api_category`, `api_endpoint`, `api_name`, `latency_ms`, `success`, `http_status`, `error_message`. |

Tablas creadas/administradas por LangGraph (`AsyncPostgresSaver.setup()`):

- `checkpoints`
- `checkpoint_blobs`
- `checkpoint_writes`
- `checkpoint_migrations`

> Las tablas de negocio (`user_context`, `sessions`, `queries`, `api_calls`) son legado del diseño original; el código actual del pipeline no las escribe explícitamente. La persistencia real de conversaciones hoy es la de LangGraph (checkpoints). No confundir ambas capas.

`init.sql` también define:

- Triggers: `trg_user_context_updated_at` (actualiza `updated_at`) y `trg_api_call_updates_query` (marca `queries.used_api=TRUE` al insertar en `api_calls`).
- Vistas: `v_session_stats`, `v_user_stats`, `v_top_intents`, `v_api_metrics`.
- Funciones: `get_conversation_history(UUID)`, `get_general_stats()`, `get_top_tramites(days INTEGER DEFAULT 30)`.
- Datos semilla: una fila `test_user_001` en `user_context`.

Estado observado de la BD: base `asistente_qro`, owner `uia_dev2`, UTF8, extensiones `uuid-ossp` y `pg_trgm`; tablas de negocio con 0–1 filas (solo semilla), checkpoints de LangGraph creciendo con cada conversación (sin política de retención/limpieza; en la revisión había ~233 checkpoints, ~677 blobs y ~3002 writes). Las tablas de negocio se crearon en el volumen inicial; `init.sql` **solo se ejecuta si el volumen está vacío**.

### 12.3 Comandos útiles

```bash
cd /home/opc/qrobot-qa/produccion/microservicios/postgres
sudo docker compose up -d
sudo docker ps --filter name=asistente_postgres --filter name=asistente_pgbouncer
sudo docker exec asistente_postgres pg_isready -U uia_dev2 -d asistente_qro
sudo docker exec asistente_postgres psql -U uia_dev2 -d asistente_qro -c '\dt'
sudo docker exec asistente_postgres psql -U uia_dev2 -d asistente_qro -c '\dv'
sudo docker exec asistente_postgres psql -U uia_dev2 -d asistente_qro -c '\df'
sudo docker exec asistente_postgres psql -U uia_dev2 -d asistente_qro -c 'SELECT count(*) FROM checkpoints;'
sudo docker logs --tail 100 asistente_postgres
sudo docker logs --tail 50 asistente_pgbouncer

# Detener / reiniciar
sudo docker compose stop
sudo docker compose start
sudo docker compose restart

# Respaldo / restauración (ejemplo)
sudo docker exec asistente_postgres pg_dump -U uia_dev2 asistente_qro > backup_$(date +%Y%m%d).sql
cat backup.sql | sudo docker exec -i asistente_postgres psql -U uia_dev2 -d asistente_qro

# PELIGRO: borra contenedores Y el volumen de datos (se pierde el historial)
# sudo docker compose down -v
```

> `psql` no está instalado en el host; usar `sudo docker exec ... psql`. El compose fija el mapeo `5434:5432`; la variable `POSTGRES_PORT` del `.env` de postgres no cambia el puerto real. El healthcheck de PgBouncer es engañoso (usa `user=postgres` y logs muestran intentos fallidos periódicos), pero no afecta a la app porque no se usa.

**El historial de conversación depende de PostgreSQL**: si se pierde el volumen, se pierden los hilos guardados por `thread_id`. Hacer respaldo con `pg_dump` antes de operaciones destructivas.

---

## 13. Cómo levantar el sistema completo

### 13.1 Requisitos y estado del servidor actual

- **Instancia OCI:** `qrobot-geq-app01-qro` (hostname `qrobotapp01`, IP `10.0.35.195`), shape `VM.Standard.E5.Flex`, Oracle Linux 9.8, 4 vCPU AMD EPYC 9J14, 15 GiB RAM (~8.4–8.5 GiB usados, ~6.7–6.8 GiB disponibles), swap 15 GiB, **sin GPU**.
- **Discos:** `/` 20G (25% usado), `/home` 12G (**65% usado, ~4.2 GB libres**; aquí vive el modelo GLiNER2), `/opt` 100G (5% usado), `/var/lib/docker` 200G (~14G usados, ~187G libres). Cuidado con descargar modelos o builds grandes en `/home`.
- **Docker:** Engine 29.x, Compose v5.x; `docker.service` activo y `enabled`. Imágenes locales: `gliner2_service-gliner2:latest` (~12.3 GB), `postgres:16-alpine` (~419 MB), `edoburu/pgbouncer:latest` (~28 MB), `qrobot/local-smoke:20261201` (no usada).
- **Redes Docker:** `postgres_asistente_network` (`172.18.0.0/16`) con `asistente_postgres` (`172.18.0.3`) y `asistente_pgbouncer` (`172.18.0.2`); `gliner2_service_default` (`172.19.0.0/16`) con `gliner2_service` (`172.19.0.2`).
- **Entorno Python del chatbot:** Conda `asistente-uia`, ruta `/opt/qrobot/conda/opc/envs/asistente-uia`, Python 3.10.22, `pip check` sin conflictos. Paquetes relevantes: `fastapi 0.162.5`, `uvicorn 0.54.0`, `langgraph 1.0.5`, `langgraph-checkpoint-postgres 3.0.2`, `psycopg 3.3.9`, `psycopg-pool 3.3.0`, `oci 2.193.0`, `httpx 0.29.0`, `pydantic 2.14.4`, `scikit-learn 1.7.2`, `openai 3.62.2`, `oci-openai 1.1.0`, `python-dotenv 1.0.1`, `requests 2.32.3`. El entorno `/opt/qrobot/venv` (Python 3.11) es para `qrobot-phoenix` y OCI CLI; no confundir.
- **OCI:** acceso a metadata (`169.254.169.254`), Instance Principal con permisos IAM, `/etc/qrobot/phoenix.json` presente. La VM está en `mx-queretaro-1`, los servicios GenAI en `us-phoenix-1`.
- **Firewall:** `firewalld` activo con `8090/tcp` abierto en la zona `public` (interfaz `enp0s5`). Docker publica `8300`, `5434`, `6432` en `0.0.0.0` y sus reglas DNAT pueden omitir `firewalld`; idealmente restringir esos puertos a `127.0.0.1` o por security list/red privada. `/chat` no tiene autenticación.
- **Arranque automático:** no hay unidades systemd, cron ni timers para el chatbot. Docker sí reinicia los contenedores (`restart: unless-stopped`), pero **la API del 8090 no arranca sola tras un reboot**. `logs/uvicorn.pid` puede estar obsoleto (en la revisión apuntaba a un PID muerto); usar `pgrep -af 'uvicorn api.main:app'` o actualizarlo al arrancar.

### 13.2 Orden de arranque

```bash
# 1) PostgreSQL + PgBouncer
cd /home/opc/qrobot-qa/produccion/microservicios/postgres
sudo docker compose up -d
sudo docker exec asistente_postgres pg_isready -U uia_dev2 -d asistente_qro

# 2) GLiNER2
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service
sudo docker compose up -d --no-build
curl -sS http://localhost:8300/health

# 3) API del chatbot (siempre desde la raíz de migracion_langgraph)
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
mkdir -p logs
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid

# 4) Verificar
sleep 3
curl -sS http://localhost:8090/health
curl -sS -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_operacion","query":"¿Cuáles son los requisitos para dar de alta un vehículo nuevo?"}'
```

> Importante: ejecutar `uvicorn` desde `/home/opc/qrobot-qa/produccion/migracion_langgraph` porque los imports y el log relativo `logs/langgraph.log` dependen del directorio de trabajo.
>
> El proceso actual de producción se lanzó con `nohup ... & disown` (un solo worker) y no tiene unidad `systemd`; tras un reinicio del servidor no arranca solo. Ejemplo de unidad sugerida (`/etc/systemd/system/qrobot-chatbot.service`), a validar antes de instalarla:
>
> ```ini
> [Unit]
> Description=Chatbot QRO FastAPI (LangGraph)
> After=network.target docker.service
> Wants=docker.service
>
> [Service]
> User=opc
> WorkingDirectory=/home/opc/qrobot-qa/produccion/migracion_langgraph
> EnvironmentFile=/home/opc/qrobot-qa/produccion/migracion_langgraph/.env
> ExecStart=/opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app --host 0.0.0.0 --port 8090
> Restart=always
> RestartSec=5
>
> [Install]
> WantedBy=multi-user.target
> ```
>
> `sudo systemctl daemon-reload && sudo systemctl enable --now qrobot-chatbot.service`. Verificar que el usuario `opc` pueda leer `/etc/qrobot/phoenix.json` y conectarse a metadata de OCI.

### 13.3 Instalación desde cero (nuevo servidor)

1. Clonar el repositorio y verificar que existan `produccion/migracion_langgraph`, `produccion/microservicios`, `produccion/models/gliner2-large-v1` (pesos no incluidos en Git) y `produccion/tramites`.
2. Instalar Docker y Docker Compose; levantar `postgres` y `gliner2_service` como arriba.
3. Crear/activar el entorno Python 3.10 (Conda recomendado) e instalar:
   ```bash
   /opt/qrobot/conda/opc/envs/asistente-uia/bin/pip install -r /home/opc/qrobot-qa/produccion/migracion_langgraph/requirements.txt
   ```
4. Copiar `.env.example` a `.env` y completar:
   - PostgreSQL (`DB_*`),
   - GLiNER (`GLINER2_URL`),
   - `RAG_BACKEND=oci_vector_store`, `OCI_VECTOR_STORE_ENABLED=true`, `OCI_VECTOR_STORE_ID`, endpoint, compartimento/región,
   - credenciales de Botmaker/AppQro si se van a usar.
5. Configurar OCI:
   - Dynamic Group + policies IAM para Instance Principal (LLM y Vector Store; bucket/conector si aplica).
   - `/etc/qrobot/phoenix.json` con `region`, `fqdn`, `endpoint_id`, `compartment_id`.
   - Bucket, conector y sincronización de documentos (sección 6).
6. Arrancar la API y validar `/health` y una consulta de trámite.
7. (Opcional) Abrir firewall:
   ```bash
   sudo firewall-cmd --list-ports
   sudo firewall-cmd --permanent --add-port=8090/tcp
   sudo firewall-cmd --reload
   ```

### 13.4 Operación diaria

```bash
# Ver proceso real y logs
pgrep -af 'uvicorn api.main:app'
tail -f /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.log
tail -f /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/langgraph.log

# Reiniciar API de forma segura (usando el PID real, no confiar en uvicorn.pid)
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
PID=$(pgrep -f 'uvicorn api.main:app' | head -1)
[ -n "$PID" ] && kill "$PID"
for i in $(seq 1 20); do kill -0 "$PID" 2>/dev/null || break; sleep 0.5; done
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 < /dev/null &
echo $! > logs/uvicorn.pid
sleep 3
curl -sS http://localhost:8090/health

# Ver contenedores y estadísticas
sudo docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
sudo docker stats --no-stream
ss -ltnp | grep -E ':(8090|8300|5434|6432)\b'
```

> Antes de reiniciar, confirmar que no haya peticiones críticas en curso; un `kill` directo corta conexiones activas. `uvicorn.log` no rota (crece por redirección); `langgraph.log` sí rota (10 MB × 5). Se recomienda logrotate para `uvicorn.log` o usar `systemd` con journald.

---

## 14. Pruebas y validación

### 14.1 Pruebas unitarias

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_rag_local.py
```

Cubren:
- Presencia y carga de los JSON canónicos y chunks.
- Retrieval local directo/global.
- Mapeo de keywords a trámites.
- Construcción de prompt con contexto local.
- Fallback del dispatcher a local cuando está habilitado.
- Normalización de items OCI (incluyendo encabezado `archivo: título: aspecto`).
- Parseo de JSON/Markdown de bucket.

### 14.2 Pruebas E2E reales (opcionales)

Requieren GLiNER2 en `:8300` y OCI Phoenix configurado. Están protegidas por la variable `RUN_E2E_TESTS=1`:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
RUN_E2E_TESTS=1 /opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_e2e_pipeline.py
```

### 14.3 Diagnóstico del pipeline sin levantar HTTP ni llamar al LLM

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph

# Router + retrieval + prompt (no llama al generador)
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py --no-generator \
  "¿Cuáles son los requisitos para dar de alta un vehículo nuevo?"

# Pipeline completo en memoria (sin checkpointer PostgreSQL, sí llama al LLM)
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py \
  "¿Cuánto cuesta dar de baja un vehículo?"
```

Salida esperada de `check_rag.py`: JSON con `rag_backend`, `intent`, `target_json`, `confidence`, `retrieval_scenario`, `num_contexts`, `retrieval_metadata`, `prompt_metadata`, `response` y `error`.

### 14.4 Prueba de búsqueda directa a OCI Vector Store

Ver `pruebasConexionOciRag/busquedaConInstancePrincipal.py` (requiere variables `OCI_VECTOR_STORE_ENDPOINT`, `VECTOR_STORE_ID`, `COMPARTMENT_ID`). Debe devolver `HTTP 200` y una lista `data` con chunks, `filename`, `score` y `content`.

---

## 15. Operación, logs y rendimiento

### 15.1 Logs

- `produccion/migracion_langgraph/logs/uvicorn.log`: arranque/errores de FastAPI y log de aplicación.
- `produccion/migracion_langgraph/logs/langgraph.log`: log rotativo de LangGraph/nodos (10 MB × 5 backups).
- Los logs incluyen etiquetas útiles:
  - `[PIPELINE]`, `[UNIFIED_ANALYZER]`, `[MAPPING]`, `[RETRIEVAL]`, `[RETRIEVAL_OCI_VS]`, `[CONTEXT_BUILDER]`, `[FIN OCI]`.
  - `ReqID` de OCI (`opc-request-id`) para rastrear en soporte OCI.
- Evitar loguear prompts completos o datos personales en nuevos desarrollos; hoy los logs imprimen resultado crudo de GLiNER y entidades.

### 15.2 Diagnóstico de rendimiento

Cuellos de botella actuales:
- **GLiNER2 en CPU** con modelo grande y 2 workers: ~6 s por consulta. El servidor tiene 4 vCPU y ~15 GB RAM; GLiNER2 consume una porción importante de RAM. No lanzar réplicas adicionales sin revisar memoria.
- **LLM OCI Phoenix**: ~6 s de espera; depende de `OCI_MAX_TOKENS` (actual 500) y del endpoint/modelo dedicado.
- **Vector Store OCI**: ~1 s por búsqueda; no es el cuello principal hoy.
- **Serialización/estado**: se resetean campos transitorios en `run_pipeline`; el checkpointer persiste el estado por `thread_id`.

Posibles mejoras futuras (no implementadas): streaming real token a token, caché de clasificaciones/consultas frecuentes, GPU o modelo más ligero para extracción, reducir `OCI_MAX_TOKENS` o usar modelo más rápido, optimizar concurrencia/workers, y acelerar redes/región.

### 15.3 Respaldos recomendados

- Repositorio Git (código y documentos).
- `.env` real y `/etc/qrobot/phoenix.json` en un gestor de secretos/respaldo seguro (no en Git).
- Volumen PostgreSQL (`postgres_postgres_data`) con `pg_dump` periódico si el historial es importante.
- `produccion/tramites/*.json` y `produccion/oci_rag_documents/` (versionados en Git).

### 15.4 Seguridad operativa (checklist)

- Restringir permisos de `.env` (chatbot y postgres) y `/etc/qrobot/phoenix.json` a `600`; no versionar secretos.
- Rotar credenciales/tokens que estén hardcodeados en `config/settings.py` (password AppQro, AES key/IV, `BM_WEBHOOK_TOKEN`) y revisar `LEVANTAMIENTO_CHATBOT.md` porque contiene un token real.
- Restringir CORS (`allow_origins`) y agregar autenticación/reverse proxy a `/chat` si se expone fuera de la red interna.
- Corregir `/webhook/botmaker/sync` para exigir siempre `auth-bm-token` (hoy si se omite el header pasa) y proteger `/webhook/botmaker/action`; usar comparación timing-safe.
- Publicar PostgreSQL/PgBouncer/GLiNER2 solo en `127.0.0.1` o red privada, no en `0.0.0.0`, y revisar security lists de OCI.
- El contenedor `asistente_postgres` expone `POSTGRES_PASSWORD` en `docker inspect` (variable de entorno); considerar Docker secrets o gestor de secretos.
- Revisar/reducir logs que imprimen entidades crudas, `user_id` y consultas; no loguear datos personales innecesarios.
- Mantener backups y probar restauración de PostgreSQL; definir retención de checkpoints (crecen indefinidamente).

---

## 16. Troubleshooting / problemas conocidos

| Síntoma | Causa probable | Solución |
|---|---|---|
| La API no arranca y loguea error de conexión | PostgreSQL caído, credenciales mal o puerto incorrecto | Verificar `docker ps`, `pg_isready`, `DB_*` en `.env`; usar `5434`, no `6432` |
| `AsyncPostgresSaver` falla en `setup()` | BD sin permisos o esquema corrupto | Revisar logs de `asistente_postgres` y credenciales; respaldar antes de tocar volumen |
| Respuestas tardan ~15 s | GLiNER2 CPU + LLM OCI | Es esperado; ver sección de rendimiento |
| GLiNER2 no responde / timeout | Contenedor caído, RAM insuficiente o modelo no montado | `docker ps`, `curl :8300/health`, `docker logs gliner2_service`; revisar memoria libre |
| `404 Authorization failed or requested resource not found` en Vector Store | Faltan policies IAM, ID/región/compartimento incorrecto, o propagación pendiente | Revisar `REPORTE_PERMISOS_OCI_RAG.md`, probar `busquedaConInstancePrincipal.py`, validar policies |
| `401` en endpoint OpenAI-compatible | Se intentó usar Bearer sin API key o firma incorrecta | Usar Instance Principal (`auth=signer`) como hace el código |
| `BucketNotFound` / `NamespaceNotFound` | Bucket inexistente/otra región o faltan permisos `read buckets/objects` | Verificar bucket/región/namespace y policies |
| `RAG_BACKEND=oci_vector_store` devuelve 0 contextos sin error | Vector Store vacío, IDs incorrectos o consulta sin match | Probar `check_rag.py --no-generator`, revisar `qdrant_metadata`, verificar sincronización en consola |
| El prompt muestra encabezados raros o aspecto `completo` | Formato de chunk distinto o `attributes` sin metadata | Revisar `parse_oci_chunk_text` y contenido indexado; regenerar documentos |
| Respuesta del LLM vacía o error OCI | Endpoint dedicado caído, `/etc/qrobot/phoenix.json` mal, IAM sin permiso o timeout | Probar `qrobot-phoenix doctor`, revisar log `[FIN OCI]`/error y `opc-request-id` |
| Webhook Botmaker 401/403 | Token/header incorrecto o variable de entorno vacía | Revisar `api/endpoints/botmaker.py` y variables `BM_WEBHOOK_TOKEN`/`BOTMAKER_TOKEN`/`WEBHOOK_TOKEN` |
| Historial de conversación "se mezcla" | `thread_id` es `user_id` (no hay `session_id` por conversación) | Usar `user_id` único por conversación/ciudadano o evolucionar el contrato para `session_id` |
| PgBouncer falla autenticación | Diferencia `md5` vs `scram-sha-256` con Postgres 16 | La app usa Postgres directo en `5434`; no cambiar a `6432` sin corregir configuración |
| Tras reiniciar la VM, la API 8090 no responde | La API corre con `nohup` sin systemd | Crear/habilitar unidad systemd (sección 13.2) o volver a lanzar uvicorn manualmente |
| `kill $(cat logs/uvicorn.pid)` no detiene nada o mata proceso incorrecto | El pid file puede estar obsoleto | Usar `pgrep -af 'uvicorn api.main:app'` y verificar PID real |
| `/webhook/botmaker/sync` responde sin token | El código solo valida si el header viene presente | Enviar siempre `auth-bm-token`; corregir el código para hacerlo obligatorio |
| `AESEncryptor` lanza `ValueError` al activar AppQro | `APPQRO_AES_KEY`/`IV` en `.env` son placeholders no hexadecimales | Poner key/IV reales de 32 hex chars o dejar AppQro deshabilitado; mover inicialización dentro de `try` |
| El contenedor GLiNER2 se reinicia o va lento | RAM limitada / 2 workers CPU / modelo grande | Revisar `free -h`, `docker stats`, logs; no aumentar workers; considerar GPU o modelo más ligero |
| `produccion-original` confunde sobre qué código corre | Es una copia histórica con Botmaker/Qdrant/vLLM más completos pero no activos | Usar siempre `produccion/migracion_langgraph` como fuente de verdad |

---

## 17. Limitaciones conocidas y deuda técnica (importante para el siguiente mantenedor)

1. **Integración API AppQro2 deshabilitada en ruteo**: el nodo `api_query_node.py` existe y está implementado, pero `consulta_api` no se emite desde GLiNER2 y el router redirige a `tramite`. Además faltan: asignación de `api_query_type`, identidad AppQro real, alineación de `api_results` con `context_builder`, credenciales AES válidas, llamadas no bloqueantes y pruebas. Es el siguiente bloque natural de trabajo (el pase de caja ya está implementado por separado en `pase_caja_node`).
2. **Botmaker**: los endpoints activos son mínimos; `/webhook/botmaker` no envía respuesta al ciudadano y descarta el resultado, `/webhook/botmaker/sync` permite omitir el token, `/webhook/botmaker/action` es un stub sin auth, y no se soporta el payload nativo. La implementación de referencia está en `produccion-original`.
3. **Memoria conversacional**: LangGraph guarda `messages` por `thread_id = user_id`, pero el `context_builder` no incluye el historial en el prompt (`_build_memory_section` deshabilitado). `session_loader` arma un resumen que tampoco se usa en el prompt. No hay `session_id` en la API; `thread_id=user_id`.
4. **Sin autenticación en `/chat`**: la API queda abierta en `0.0.0.0:8090` con CORS `*` y `allow_credentials=True`; cualquier equipo con acceso de red puede invocarla. Considerar firewall/red privada/reverse proxy con auth antes de exponer a Internet.
5. **Credenciales por defecto en `settings.py` y placeholders**: hay valores heredados/ejemplo en el código (password/AES/BM token) y tokens reales en docs (p. ej. `LEVANTAMIENTO_CHATBOT.md`); mover a variables obligatorias, rotar y restringir permisos de archivos.
6. **Arranque no persistente**: la API corre con `nohup` sin `systemd`; los contenedores Docker sí tienen reinicio por Docker/compose. `logs/uvicorn.pid` puede estar obsoleto.
7. **Documentación histórica mezclada**: `produccion-original/` y guías viejas mencionan Qdrant, vLLM/Mistral, Jina, PgBouncer, etc. No son necesarios para la operación actual del chatbot OCI; tratar con cuidado antes de borrar/mover. `DEPLOYMENT_GUIDE.md` referencia scripts que no existen.
8. **Cobertura de reglas de trámites**: solo 10 reglas explícitas para 18 trámites; ampliar y probar con corpus real de preguntas.
9. **Caché de embeddings/consultas**: no existe; cada consulta hace llamada real a OCI Vector Store y GLiNER2.
10. **Observabilidad limitada**: no hay métricas Prometheus/tracing estructurado; solo logs. `opc-request-id` se registra en generación, no se devuelve al cliente. `correlation_id` no se propaga desde la API. `/health` no verifica dependencias en vivo.
11. **Streaming no real**: `/chat/stream` ejecuta el pipeline completo y emite un único evento SSE final, no tokens incrementales del LLM.
12. **GLiNER2 en CPU y sin reproducibilidad de build**: `--workers 2` duplica el modelo (~4.9 GiB RAM) y tarda ~5.7 s; `server.py` tiene `CombinedRequest` duplicado y `/extract_combined` declarado después de `if __name__ == "__main__"` (solo funciona con `uvicorn server:app`); `gliner2`/`torch` sin pin y base CUDA innecesaria de 12.3 GB.
13. **Puertos expuestos y `init.sql`**: Docker publica 8300/5434/6432 en `0.0.0.0`; `init.sql` no se re-ejecuta en volumen existente, sus triggers no son idempotentes y `POSTGRES_PORT` del `.env` se ignora en compose. Las tablas de negocio `user_context/sessions/queries/api_calls` son legado sin uso actual.
14. **Checkpoints sin retención**: las tablas `checkpoint*` crecen con cada conversación; no hay purga ni política de retención. `anonimo` o `test_oci` reutilizados comparten historial.
15. **`api_query_type` inconsistente**: `PipelineState` declara `adeudo_placa` pero `api_query_node` no lo soporta; `placas_filtro` tampoco se usa.
16. **Dependencias legacy**: `requirements.txt` incluye `qdrant-client`, `locust`, `sse-starlette`, `langchain-openai`, etc. que no se usan en el flujo actual; `QDRANT_URL`, `JINA_URL`, `GENERATOR_URL`, `CLASSIFIER_URL`, `CANARY_STT_URL` siguen en settings/.env pero no hay servicios levantados de esos.

---

## 18. Ruta sugerida para aprender el sistema (para quien lo herede)

1. Leer este documento completo y el diagrama de arquitectura.
2. Revisar `api/main.py`, `api/models.py` y `api/endpoints/chat.py` (contrato HTTP).
3. Leer `langgraph_core.py` y `state/schema.py` (flujo y estado).
4. Leer `nodes/router_node.py` de arriba a abajo, ejecutando `scripts/check_rag.py --no-generator` con varias preguntas para ver cómo cambian `intent`, `target_json`, `aspectos_interes` y `extracted_entities`.
5. Leer `nodes/qdrant_context_retrieval_node.py`, `nodes/retrieval_oci_vector_store.py`, `rag/contexts.py` y `rag/scenarios.py`; probar `busquedaConInstancePrincipal.py`.
6. Leer `nodes/context_builder_node.py` y `nodes/generator_node.py`; revisar la sección `[FIN OCI]` en `logs/uvicorn.log`.
7. Revisar `produccion/microservicios/gliner2_service/server.py` y `produccion/microservicios/postgres/init.sql`.
8. Hacer una modificación pequeña de prueba en un JSON de trámite, regenerar documentos y observar el ciclo completo hasta el Vector Store.
9. Recién después abordar la integración de APIs gubernamentales y las optimizaciones de velocidad.

---

## 19. Anexos

### 19.1 Cheat sheet de comandos

```bash
# Estado general
sudo docker ps
curl -sS http://localhost:8090/health
curl -sS http://localhost:8300/health

# Logs
tail -f /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.log
tail -f /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/langgraph.log
sudo docker logs --tail 100 asistente_postgres
sudo docker logs --tail 100 gliner2_service

# Chat de prueba
curl -sS --max-time 60 -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_manual","query":"requisitos para dar de alta un vehículo nuevo"}'

# Diagnóstico RAG sin LLM
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py --no-generator "cuanto cuesta dar de baja un vehiculo"

# Regenerar documentos OCI
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py

# Pruebas unitarias
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_rag_local.py

# OCI CLI con Instance Principal
/usr/local/bin/qrobot-oci os ns get
/usr/local/bin/qrobot-phoenix doctor
```

### 19.2 Glosario

| Término | Significado |
|---|---|
| **RAG** | Retrieval-Augmented Generation: recuperar contexto antes de generar respuesta |
| **Vector Store** | Índice vectorial gestionado por OCI con embeddings y búsqueda semántica |
| **Chunk** | Fragmento de documento indexado (en este proyecto, 9 por trámite) |
| **Instance Principal** | Identidad IAM automática de una instancia de cómputo OCI |
| **Dynamic Group** | Grupo IAM que agrupa instancias por reglas (p. ej. instance.id) |
| **Checkpoint / thread_id** | Estado persistido por LangGraph en PostgreSQL; aquí `thread_id = user_id` |
| **Escenario directo / multi / global** | Estrategias de selección de chunks según confianza y ambigüedad |
| **Dedicated endpoint** | Endpoint dedicado de OCI Generative AI usado para el LLM Phoenix |
| **GLiNER2** | Modelo de extracción de entidades y clasificación usado por el router |

### 19.3 Mapa de documentación existente en el repo

| Documento | Estado | Cuándo usarlo |
|---|---|---|
| `DOCUMENTACION_SISTEMA_CHATBOT.md` (este) | **Vigente / fuente de verdad** | Onboarding, mantenimiento, operación y arquitectura completa |
| `produccion/migracion_langgraph/RAG_OCI.md` | Vigente para el backend RAG | Cambios específicos de Vector Store, backends y script de documentos |
| `produccion/migracion_langgraph/GUIA_OCI_RAG_CONSOLA.md` | Vigente/extensa para OCI | Crear bucket, conector, Vector Store, permisos y operación de consola |
| `LEVANTAMIENTO_CHATBOT.md` | Parcialmente desactualizado (etapa pre-Vector Store; contiene secretos) | Referencia de infraestructura/operación base; no usarlo para el estado RAG actual |
| `produccion/migracion_langgraph/DEPLOYMENT_GUIDE.md` | Histórico/desactualizado | Solo antecedentes de la arquitectura con Qdrant/vLLM/GPU |
| `RAG_OCI_VECTOR_STORE_BUCKET.md` | Histórico (investigación/diseño inicial) | Contexto de la migración y decisiones; no refleja permisos actuales |
| `pruebasConexionOciRag/REPORTE_PERMISOS_OCI_RAG.md` | Vigente como evidencia de permisos | Compartir con administrador OCI si vuelve a fallar autorización |
| `produccion-original/` | Copia histórica | Consultar implementaciones de referencia (p. ej. Botmaker completo); **no ejecutar en producción** |

---

*Fin del documento. Si se modifica la arquitectura, el contrato HTTP, las variables de entorno o el flujo de OCI, actualizar este archivo junto con el código y `RAG_OCI.md`.*
