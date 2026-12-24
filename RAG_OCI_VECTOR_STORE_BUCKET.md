# Reemplazo del RAG actual por RAG gestionado en OCI

> **Proyecto:** Chatbot de trámites vehiculares de Querétaro (`migracion_langgraph`)
> **Servidor:** `qrobotapp01` (`10.0.35.195`, región de la VM: `mx-queretaro-1`)
> **Región de Generative AI:** `us-phoenix-1`
> **Fecha:** 2026-12-15
> **Objetivo:** reemplazar el RAG basado en Qdrant/archivos locales por uno que consuma documentos subidos desde la consola de OCI, usando un **Vector Store gestionado de OCI Generative AI**, un **bucket de OCI Object Storage**, o **ambos**.

---

## 1. Punto de partida real del proyecto

Hoy el chatbot **no tiene RAG documental activo**:

- `qdrant_context_retrieval_node.py` es un stub: no importa `qdrant_client`, no consulta Qdrant, no lee `TRAMITES_DIR` ni usa embeddings. Solo devuelve `qdrant_contexts=[]` y `retrieval_scenario="sin_contexto_vectorial"`.
- No hay contenedor Qdrant, ni Jina, ni `TRAMITES_DIR` (`/data/ai-projects/...` no existe).
- El grafo LangGraph sí funciona completo:

```text
session_loader → unified_analyzer → qdrant_retrieval → context_builder → generator (OCI Phoenix)
```

- `context_builder_node.py` ya arma el prompt usando `state["qdrant_contexts"]` con este formato esperado por contexto:

```python
{"id": "...", "text": "...", "content": "...", "source": "oci://bucket/archivo", "score": 0.87}
```

- `generator_node.py` llama al endpoint dedicado de OCI Generative AI (Phoenix) con Instance Principal y `/etc/qrobot/phoenix.json`. **No hay que cambiar el generador** si mantenemos el retrieval como nodo separado que llena `qdrant_contexts`.
- La API se sirve en el puerto `8090` con el entorno Conda `/opt/qrobot/conda/opc/envs/asistente-uia`.

### Lo que ya está disponible en el servidor

| Recurso | Estado |
|---|---|
| Instance Principal de la VM | Funciona para el endpoint dedicado de chat (`/etc/qrobot/phoenix.json`) |
| CLI `qrobot-oci` (3.97.1, wrapper con Instance Principal) | Funciona; `os ns get` devuelve namespace `axk1pncficnt` |
| SDK `oci` en Conda (`2.193.0`) | Incluye `oci.generative_ai` (connectors/sync) y `oci.generative_ai_inference` (`embed_text`, `chat`) y `oci.object_storage` |
| OpenAI SDK en Conda (`3.62.2`) | Instalado; útil para la API OpenAI-compatible del Vector Store |
| Endpoint dedicado de chat | `https://qrobot.pe.inference.generativeai.us-phoenix-1.oci.oraclecloud.com` |
| Bucket de Object Storage | **Desconocido/no listable** actualmente |
| Vector Store | **No existe todavía / no autorizado para listar** |
| Permisos IAM del Instance Principal | Solo acotados a chat/inference y `os ns get`; **no** permiten listar Semantic Store, Vector Store Connectors, modelos ni buckets (`NotAuthorizedOrNotFound` / `NamespaceNotFound`) |

> **Conclusión importante:** antes de integrar código hay que habilitar permisos IAM y crear/proporcionar el bucket y el vector store. La VM ya tiene la autenticación base (Instance Principal), pero le faltan las policies para el nuevo servicio.

---

## 2. Qué opciones hay en OCI (y cuál conviene)

| Opción | Qué es | Quién hace el retrieval | Recomendación |
|---|---|---|---|
| **A. Vector Store gestionado de OCI Generative AI** | Índice vectorial gestionado con búsqueda semántica/híbrida, chunks, scores y filtros por metadata | OCI; la app llama a `POST /vector_stores/{id}/search` | Sí, es el equivalente gestionado más directo a Qdrant |
| **B. Bucket de Object Storage solo** | Solo almacenamiento de archivos; no indexa ni genera embeddings | Tu app: descarga, parsea, chunkea, embebe y busca | Útil si necesitas control total de chunking/modelo; más mantenimiento |
| **C. Bucket + Vector Store (recomendado)** | El bucket es la fuente de verdad donde subes documentos desde consola; un **Vector Store Connector** sincroniza bucket → Vector Store | OCI indexa y busca; la app solo consulta el Vector Store | **Camino recomendado** para “subir desde la consola de OCI” |
| **D. OCI Generative AI Agents** | Servicio de agentes gestionados con Knowledge Base + Data Source + Ingestion Jobs + Agent Endpoint | OCI gestiona también el agente/orquestación | Alternativa de más alto nivel; más piezas y pricing propio; no necesaria si ya tienes FastAPI/LangGraph |

> **No confundir** con **Semantic Store**: es un Vector Store con datos estructurados para NL2SQL, no para RAG de PDFs/TXT.

Para tu caso, el flujo recomendado es:

```text
Consola OCI: Storage → Bucket → subir PDFs/TXT/MD/HTML/JSON
                │
                │ Vector Store Connector (OciObjectStorageConfiguration)
                │ sync manual (Perform Data Sync) o programado (interval/cron)
                ▼
OCI Generative AI Vector Store (chunks + embeddings gestionados)
                │
                │ POST .../openai/v1/vector_stores/{id}/search
                ▼
FastAPI/LangGraph: qdrant_context_retrieval_node → context_builder → generator
                                                              │
                                                              ▼
                                             Endpoint dedicado OCI Phoenix (Mistral)
```

---

## 3. Paso a paso desde la consola de OCI

### 3.1 Crear el bucket y subir los documentos

1. En la consola de OCI, selecciona el compartimento correcto (el mismo donde estará el Vector Store).
2. Ve a **Storage → Object Storage & Archive Storage → Buckets**.
3. Crea el bucket (por ejemplo `qrobot-rag-tramites`) en la región adecuada y accesible desde la VM (ver nota de región más abajo).
4. Sube los documentos al bucket (botón **Upload**) o crea carpetas lógicas usando prefijos, por ejemplo:
   - `tramites/`
   - `manuales/`
   - `normativa/`
5. **Formatos seguros documentados por OCI** (guía de ingestión desde Object Storage):

| Formato | Extensión | Límite | Notas |
|---|---|---|---|
| PDF | `.pdf` | ≤ 100 MB | PDFs con contraseña fallan |
| Texto | `.txt` | ≤ 100 MB | UTF-8 recomendado |
| Markdown | `.md` | ≤ 100 MB | Imágenes ignoradas |
| HTML | `.html` | ≤ 100 MB | Solo contenido visible |
| JSON | `.json` | ≤ 100 MB | UTF-8; mejor evitar JSON muy anidado |

- **DOCX no está documentado** para ingestión gestionada: conviértelo a PDF/TXT/MD antes de subirlo.
- Organiza nombres descriptivos y, si quieres citar fuentes, usa el nombre del archivo como referencia.
- Opcionalmente puedes agregar metadata para filtros (`_metadata_schema.json`, `<archivo>.metadata.json`); máximo 20 campos por archivo.

> **Nota de región:** la VM está en `mx-queretaro-1`, pero Generative AI se usa en `us-phoenix-1`. El namespace visible de Object Storage es `axk1pncficnt`. Crea el bucket en una región soportada/accesible y confirma con el equipo OCI que el conector y la VM pueden acceder a él. Revisa también la pestaña **How to use** del Vector Store para copiar el endpoint exacto de tu tenancy.

### 3.2 Crear el Vector Store

1. En la consola: **Analytics & AI → AI Services → Generative AI → Vector stores**.
2. Pulsa **Create vector store**.
3. Configura:
   - **Name**: por ejemplo `qrobot-tramites-rag`.
   - **Compartment**: el compartimento del proyecto.
   - **Data Source Type**: **Unstructured data** (para documentos/RAG; no elijas Structured data).
   - **Expiration policy**: inactividad entre 1 y 365 días (por defecto 100). Ajusta según necesidad.
   - Metadata opcional (hasta 16 pares clave-valor).
4. Crea y espera a que el estado pase de `in_progress` a **`completed`**.
5. Copia el **Vector Store ID** y la URL base que muestre la pestaña **How to use**.

> No hay un flujo documentado de “subir archivos directo al Vector Store desde la consola”. La carga directa es por API (`POST /files` + `POST /vector_stores/{id}/file_batches`). Para subir desde consola, usa **bucket + connector**.

### 3.3 Crear el Data Sync Connector (bucket → Vector Store)

1. Entra al detalle del Vector Store creado y abre la pestaña **Data sync connectors**.
2. Pulsa **Create data sync connector**.
3. Selecciona:
   - Nombre/descripción y compartimento.
   - Bucket de Object Storage.
   - Prefijo/carpeta (por ejemplo `tramites/`) o archivos específicos.
4. Crea el conector.
5. Ejecuta **Data sync → Perform** (sincronización manual) para indexar los archivos actuales.
6. Revisa la pestaña **Files** del Vector Store y el estado de la sincronización; debe finalizar correctamente con archivos `completed`.
7. Para probar la recuperación, usa **Details → Storage Used → Try semantic search** con una pregunta de prueba en español.

### 3.4 Sincronización cuando se suban nuevos documentos

- **Sync manual:** cada vez que subas archivos nuevos o modifiques/elimines existentes, ejecuta **Perform Data Sync** en la consola (o vía API/CLI).
- **Sync programado:** se puede configurar por API/CLI/SDK con `ScheduleIntervalConfig` (`HOURLY`/`DAILY`, intervalo) o `ScheduleCronConfig` (`cronExpression`). Verifica si la consola de tu tenancy expone esta programación al crear/editar el conector; si no, se configura con `qrobot-oci` o SDK.
- **No hay trigger event-driven documentado** (no se dispara automáticamente al subir un objeto). Si necesitas inmediatez, agrega un botón/endpoint en tu app que fuerce el sync, o usa un schedule corto.

Ejemplo de schedule por CLI (cuando existan permisos):

```bash
export COMPARTMENT_ID="<compartment-ocid>"
export VECTOR_STORE_ID="<vector-store-id>"
export CONNECTOR_ID="<connector-ocid>"

# Crear conector con sync diario (la configuración de Object Storage va en JSON)
cat > oss-config.json <<'JSON'
{
  "type": "OBJECT_STORAGE_FILES",
  "storageConfigList": [
    {
      "namespace": "axk1pncficnt",
      "bucketName": "qrobot-rag-tramites",
      "prefixList": ["tramites/"]
    }
  ]
}
JSON

/usr/local/bin/qrobot-oci generative-ai vector-store-connector \
  create-vector-store-connector-schedule-interval-config \
  --compartment-id "$COMPARTMENT_ID" \
  --vector-store-id "$VECTOR_STORE_ID" \
  --display-name "qrobot-tramites-daily" \
  --configuration file://oss-config.json \
  --schedule-config-frequency DAILY \
  --schedule-config-interval 1 \
  --schedule-config-state ENABLED

# Forzar sync manual
/usr/local/bin/qrobot-oci generative-ai vector-store-connector-file-sync create \
  --vector-store-connector-id "$CONNECTOR_ID" \
  --display-name "sync-manual-001"

# Ver estado/logs/stats
/usr/local/bin/qrobot-oci generative-ai vector-store-connector-file-sync-collection \
  list-vector-store-connector-file-syncs \
  --compartment-id "$COMPARTMENT_ID" \
  --vector-store-connector-id "$CONNECTOR_ID" --all

/usr/local/bin/qrobot-oci generative-ai vector-store-connector-stats get \
  --vector-store-connector-id "$CONNECTOR_ID"
```

> Usa siempre `/usr/local/bin/qrobot-oci` (wrapper con Instance Principal y región Phoenix). El comando `oci` del PATH apunta a `/home/opc/bin/oci`, que no tiene configuración (`~/.oci/config` no existe).

---

## 4. IAM y autenticación

### 4.1 Principales

- **App FastAPI en la VM:** Instance Principal (ya funciona para chat). Hay que crear/ajustar un **Dynamic Group** para la instancia y policies.
- **Conector de Vector Store:** actúa como principal `generativeaivectorconnector` y necesita leer Object Storage.
- **Usuario de consola:** necesita permisos para crear/gestionar bucket, archivos, Vector Store y conector.

### 4.2 Dynamic Group y policies mínimas

Ejemplo de Dynamic Group para la VM:

```text
all {instance.id = '<ocid1.instance... de qrobotapp01>'}
```

Policies sugeridas (ajustar nombres de compartimento/recursos; validar con Policy Simulator):

```text
# Runtime de la app: consultar/buscar en Vector Store (y chat/embeddings si aplica)
allow dynamic-group qrobot-vm-dg to use generative-ai-family in compartment <COMPARTMENT_NAME>

# Si prefieres mínimo privilegio, probar/validar granular:
# allow dynamic-group qrobot-vm-dg to read generative-ai-vector-store in compartment <COMPARTMENT_NAME>
# allow dynamic-group qrobot-vm-dg to read generative-ai-vectorstore-file in compartment <COMPARTMENT_NAME>

# El conector debe poder leer el bucket
allow any-user to read object-family in compartment <COMPARTMENT_NAME>
where ALL {request.principal.type='generativeaivectorconnector'}

# Si la app además va a leer/descargar documentos directamente del bucket (enfoque bucket-only):
allow dynamic-group qrobot-vm-dg to read buckets in compartment <COMPARTMENT_NAME>
allow dynamic-group qrobot-vm-dg to read objects in compartment <COMPARTMENT_NAME>
where target.bucket.name = 'qrobot-rag-tramites'
```

> La policy oficial del conector también puede expresarse con un Dynamic Group de `resource.type='generativeaivectorconnector'`. Si tu tenancy restringe `any-user`, usa esa variante.
>
> **Estado actual:** las pruebas de solo lectura desde la VM (`list-semantic-stores`, `list-vector-store-connectors`, `os bucket list`) devuelven `NotAuthorizedOrNotFound` / `NamespaceNotFound`. Hay que pedir al administrador de OCI que aplique las policies y/o cree los recursos.

### 4.3 Permisos del usuario que administra desde consola

- Buckets/objetos: `manage buckets`, `manage objects` (o `manage object-family`).
- Vector Stores/Connectores/Files: `manage generative-ai-vector-store`, `manage generative-ai-vectorstore-connector`, `manage generative-ai-vectorstore-file`, `manage generative-ai-file`, `manage generative-ai-project` (o `manage generative-ai-family` en un compartimento de proyecto).
- IAM (crear dynamic groups/policies): rol de administrador.

---

## 5. Cómo consultar el Vector Store desde la VM

### 5.1 Endpoint

Usa el endpoint que copie la pestaña **How to use** del Vector Store. Las variantes documentadas son:

- `https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1` (tutorial oficial de API keys / data plane)
- `https://generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1` (control plane para gestión)
- Algunas páginas de Files usan `https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/openai/v1` (sin `/20231130`).

**Importante:** el endpoint dedicado actual de chat (`https://qrobot.pe.inference.generativeai.us-phoenix-1.oci.oraclecloud.com`) **no responde** a rutas de vector stores (`/20231130/actions/v1/vector_stores`, `/openai/v1/vector_stores` dieron 404). No lo uses para el Vector Store.

### 5.2 Búsqueda (REST, sin dependencias nuevas)

La búsqueda no genera respuesta con LLM; devuelve chunks con score. El generador actual (LangGraph) sigue siendo el que redacta la respuesta usando esos chunks.

```bash
# Prueba rápida; ajustar endpoint según pestaña How to use
export BASE_URL="https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1"
export VECTOR_STORE_ID="<vector-store-id>"

curl -sS -X POST "$BASE_URL/vector_stores/$VECTOR_STORE_ID/search" \
  -H "Content-Type: application/json" \
  -H "opc-compartment-id: <compartment-ocid>" \
  -H "Authorization: Bearer <token-o-api-key>" \
  -d '{"query":"¿Cuáles son los requisitos para dar de alta un vehículo?","max_num_results":5}'
```

Con Instance Principal (recomendado en la VM), usando Python y el SDK `oci` (ya instalado en Conda):

```python
import os, json, requests, oci

BASE = "https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1"
VECTOR_STORE_ID = os.environ["OCI_VECTOR_STORE_ID"]
COMPARTMENT_ID = os.environ["OCI_COMPARTMENT_ID"]

signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
r = requests.post(
    f"{BASE}/vector_stores/{VECTOR_STORE_ID}/search",
    json={"query": "requisitos alta vehicular", "max_num_results": 5},
    headers={
        "Content-Type": "application/json",
        "opc-compartment-id": COMPARTMENT_ID,
    },
    auth=signer,
    timeout=30,
)
r.raise_for_status()
print(json.dumps(r.json(), indent=2, ensure_ascii=False))
```

Respuesta esperada (formato OpenAI-compatible):

```json
{
  "object": "vector_store.search_results.page",
  "search_query": ["requisitos alta vehicular"],
  "data": [
    {
      "file_id": "file_...",
      "filename": "alta_vehicular.pdf",
      "score": 0.91,
      "attributes": {"tipo": "tramite"},
      "content": [
        {"type": "text", "text": "Requisitos: ..."}
      ]
    }
  ],
  "has_more": false,
  "next_page": null
}
```

Notas de búsqueda:
- `max_num_results` limita **chunks** (1–50, default 10), no documentos.
- Se soportan filtros por metadata/attributes (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `nin`, `and`/`or`).
- `rewrite_query` y ranker personalizado **no están soportados** en OCI; usar `ranking_options` `auto`/`none` o omitir.

### 5.3 Alternativa con SDK `openai` + `oci-genai-auth`

El tutorial oficial usa:

```bash
/opt/qrobot/conda/opc/envs/asistente-uia/bin/pip install oci-genai-auth
```

```python
import os, httpx
from openai import OpenAI
from oci_genai_auth import OciInstancePrincipalAuth

REGION = os.getenv("OCI_REGION", "us-phoenix-1")
BASE_URL = f"https://inference.generativeai.{REGION}.oci.oraclecloud.com/20231130/openai/v1"

client = OpenAI(
    base_url=BASE_URL,
    api_key="not-used",
    http_client=httpx.Client(
        auth=OciInstancePrincipalAuth(),
        headers={"opc-compartment-id": os.environ["OCI_COMPARTMENT_ID"]},
        timeout=60,
    ),
)

res = client.vector_stores.search(
    vector_store_id=os.environ["OCI_VECTOR_STORE_ID"],
    query="requisitos alta vehicular",
    max_num_results=5,
)
for item in res.data:
    text = "\n".join(c.text for c in item.content if c.type == "text")
    print(item.filename, item.score, text)
```

> La ruta con `requests` + SDK `oci` evita instalar un paquete extra; la ruta `openai` + `oci-genai-auth` es la documentada por Oracle. Ambas usan Instance Principal.

---

## 6. Integración en el código del chatbot

### 6.1 Archivos a tocar

| Archivo | Cambio |
|---|---|
| `config/settings.py` | Agregar variables `RAG_BACKEND`, `OCI_VECTOR_STORE_*`, `OCI_OBJECT_STORAGE_*`, `RAG_TOP_K`, `RAG_MAX_CONTEXT_CHARS` con defaults seguros (`RAG_BACKEND=legacy`) |
| `.env.example` (y `.env` cuando se apruebe) | Documentar/definir las nuevas variables; no activar por defecto hasta validar |
| `nodes/retrieval_oci_vector_store.py` (nuevo) | Consultar `POST /vector_stores/{id}/search` y mapear resultados al formato de contextos |
| `nodes/retrieval_oci_object_storage.py` (nuevo, opcional) | Leer objetos del bucket, cachear, parsear y rankear (enfoque bucket-only o fallback) |
| `nodes/qdrant_context_retrieval_node.py` | Convertirlo en dispatcher según `RAG_BACKEND`, conservando el nombre de la función y la clave `qdrant_contexts` para no romper el grafo |
| `nodes/context_builder_node.py` | Ya consume `qdrant_contexts`; opcionalmente aceptar strings y limitar caracteres/citar `source` |
| `state/schema.py` | Reutilizar `qdrant_contexts`; opcionalmente agregar `retrieval_backend` / `retrieval_error` |
| `scripts/oci_rag_admin.py` (nuevo, opcional) | Crear conector/manual sync/ver estado usando `oci.generative_ai`; útil cuando la consola no tenga schedule |
| `tests/test_retrieval_oci.py` (nuevo) | Pruebas con mocks y degradación a contexto vacío |
| `nodes/generator_node.py` | **Sin cambios** (sigue usando el endpoint dedicado OCI Phoenix y `llm_prompt`) |
| `langgraph_core.py` | **Sin cambios obligatorios**; agregar reset de campos nuevos si se añaden al estado |

### 6.2 Variables de entorno propuestas

```ini
# === Selección de backend RAG ===
# legacy (actual, contexto vacío) | oci_vector_store | oci_object_storage
RAG_BACKEND=legacy
RAG_TOP_K=5
RAG_MAX_CONTEXT_CHARS=6000

# === OCI Generative AI Vector Store ===
OCI_VECTOR_STORE_ENABLED=false
OCI_VECTOR_STORE_ID=
OCI_VECTOR_STORE_ENDPOINT=https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1
OCI_VECTOR_STORE_TOP_K=5
OCI_VECTOR_STORE_TIMEOUT=30

# === OCI Object Storage (enfoque bucket-only / referencia) ===
OCI_OBJECT_STORAGE_ENABLED=false
OCI_OBJECT_STORAGE_NAMESPACE=axk1pncficnt
OCI_OBJECT_STORAGE_BUCKET=qrobot-rag-tramites
OCI_OBJECT_STORAGE_PREFIX=tramites/
OCI_OBJECT_STORAGE_REGION=mx-queretaro-1
OCI_OBJECT_STORAGE_CACHE_DIR=/data/qrobot/rag/cache
OCI_OBJECT_STORAGE_REFRESH_SECONDS=300
OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES=5242880

# === Embeddings OCI (solo si haces embeddings tú mismo en bucket-only) ===
OCI_EMBED_MODEL_ID=cohere.embed-v4.0
OCI_EMBED_INPUT_TYPE=SEARCH_QUERY
OCI_EMBED_DIMENSIONS=1536
```

Reutiliza `OCI_PHOENIX_CONFIG_PATH`, `OCI_REGION`, `OCI_COMPARTMENT_ID` ya existentes en `settings.py`.

### 6.3 Nodo de retrieval para Vector Store

```python
# nodes/retrieval_oci_vector_store.py
import asyncio
import json
import logging
import pathlib

import oci
import requests

from config.settings import settings

logger = logging.getLogger(__name__)
_CFG = None


def _load_oci_cfg():
    global _CFG
    if _CFG is None:
        cfg = json.loads(pathlib.Path(settings.OCI_PHOENIX_CONFIG_PATH).read_text(encoding="utf-8"))
        if settings.OCI_REGION:
            cfg["region"] = settings.OCI_REGION
        if settings.OCI_COMPARTMENT_ID:
            cfg["compartment_id"] = settings.OCI_COMPARTMENT_ID
        _CFG = cfg
    return _CFG


def _search_sync(query: str) -> list[dict]:
    cfg = _load_oci_cfg()
    store_id = settings.OCI_VECTOR_STORE_ID
    if not store_id:
        return []

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    url = f"{settings.OCI_VECTOR_STORE_ENDPOINT.rstrip('/')}/vector_stores/{store_id}/search"
    resp = requests.post(
        url,
        json={
            "query": query,
            "max_num_results": settings.OCI_VECTOR_STORE_TOP_K,
        },
        headers={
            "Content-Type": "application/json",
            "opc-compartment-id": cfg["compartment_id"],
        },
        auth=signer,
        timeout=settings.OCI_VECTOR_STORE_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()

    contexts = []
    for item in data.get("data", []):
        content = item.get("content") or []
        text = "\n".join(
            c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"
        ).strip()
        if not text:
            continue
        contexts.append({
            "id": item.get("file_id"),
            "text": text,
            "content": text,
            "source": item.get("filename") or item.get("file_id"),
            "score": item.get("score"),
            "attributes": item.get("attributes"),
        })
    return contexts


async def retrieve_from_oci_vector_store(state) -> list[dict]:
    query = state.get("query_original", "")
    if not query.strip():
        return []
    return await asyncio.to_thread(_search_sync, query)
```

### 6.4 Dispatcher en `qdrant_context_retrieval_node.py`

```python
async def qdrant_context_retrieval_node(state: PipelineState) -> PipelineState:
    state = dict(state)
    backend = settings.RAG_BACKEND.lower()
    contexts = []
    scenario = "sin_contexto_vectorial"
    try:
        if backend == "oci_vector_store" and settings.OCI_VECTOR_STORE_ENABLED:
            from nodes.retrieval_oci_vector_store import retrieve_from_oci_vector_store
            contexts = await retrieve_from_oci_vector_store(state)
            scenario = "oci_vector_store" if contexts else "sin_contexto_vectorial"
        elif backend == "oci_object_storage" and settings.OCI_OBJECT_STORAGE_ENABLED:
            from nodes.retrieval_oci_object_storage import retrieve_from_object_storage
            contexts = await retrieve_from_object_storage(state)
            scenario = "oci_object_storage" if contexts else "sin_contexto_vectorial"
    except Exception as exc:
        logger.warning(
            f"[{state.get('correlation_id', 'unknown')}] retrieval degradado: {exc}"
        )
        contexts = []
        scenario = "sin_contexto_vectorial"

    state["qdrant_contexts"] = contexts
    state["retrieval_scenario"] = scenario
    return state
```

Con esto:

- Si OCI falla o no hay configuración, el chatbot **sigue respondiendo** como hoy (degradación controlada).
- `context_builder_node.py` ya arma el prompt con los `text` de los contextos.
- `generator_node.py` no cambia: sigue generando con OCI Phoenix.
- La metadata de `POST /chat` mostrará `"scenario": "oci_vector_store"` y `"num_contexts"` mayor a 0 cuando el RAG esté funcionando.

### 6.5 Enfoque bucket-only (sin Vector Store)

Si se decide leer directamente el bucket sin crear Vector Store:

1. Agregar `nodes/retrieval_oci_object_storage.py`.
2. Usar `oci.object_storage.ObjectStorageClient` con Instance Principal:
   - `list_objects(namespace, bucket, prefix=...)`
   - `get_object(namespace, bucket, object_name)`
3. Descargar PDF/TXT/MD/HTML/JSON, extraer texto (para PDF agregar `pypdf` o `pdfplumber` al entorno), fragmentar y cachear en memoria/disco.
4. Rankear:
   - **Mínimo:** TF-IDF/BM25 con `scikit-learn` (ya instalado en el entorno); no requiere permisos de embeddings.
   - **Con embeddings OCI:** `GenerativeAiInferenceClient.embed_text` con `cohere.embed-v4.0` (`OnDemandServingMode(model_id="cohere.embed-v4.0")`, dimensiones 256/512/1024/1536) y similitud coseno. Precomputar embeddings de documentos y actualizar caché al cambiar objetos.
5. Por qué no es el camino recomendado para “subir desde consola”: cada archivo nuevo requiere que la app detecte el cambio, lo descargue, lo parsee y reindexe; tú mantienes toda la tubería.

Recomendación: usar **bucket + connector + Vector Store** (sección 3) y dejar bucket-only solo como fallback o si se necesita control fino de chunking/modelo.

---

## 7. Pruebas y despliegue sin romper el puerto 8090

1. **Dejar `RAG_BACKEND=legacy` por defecto** en `.env`; el flujo actual no cambia.
2. Probar el retrieval aislado (sin tocar uvicorn ni PostgreSQL):

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph

RAG_BACKEND=oci_vector_store \
OCI_VECTOR_STORE_ENABLED=true \
OCI_VECTOR_STORE_ID="<vector-store-id>" \
OCI_COMPARTMENT_ID="<compartment-ocid>" \
OCI_REGION=us-phoenix-1 \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python - <<'PY'
import asyncio
from nodes.retrieval_oci_vector_store import retrieve_from_oci_vector_store
ctx = asyncio.run(retrieve_from_oci_vector_store(
    {"query_original": "requisitos para alta de vehículo"}
))
print("contextos:", len(ctx))
for c in ctx:
    print(c.get("source"), c.get("score"), c["text"][:120])
PY
```

3. Probar el grafo **stateless** (no usa checkpointer PostgreSQL):

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
RAG_BACKEND=oci_vector_store OCI_VECTOR_STORE_ENABLED=true \
OCI_VECTOR_STORE_ID="<vector-store-id>" \
OCI_COMPARTMENT_ID="<compartment-ocid>" \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python - <<'PY'
import asyncio
from langgraph_core import get_application_stateless
app = get_application_stateless()
state = {
    "user_id": "test_rag_stateless",
    "query_original": "requisitos para alta de vehículo",
    "messages": [],
    "qdrant_contexts": [],
    "llm_prompt": "",
}
out = asyncio.run(app.ainvoke(state))
print("scenario:", out.get("retrieval_scenario"))
print("num_contexts:", len(out.get("qdrant_contexts", [])))
print("response:", out.get("response_final", "")[:300])
PY
```

4. Probar HTTP en un puerto alterno (`8091`) con variables de entorno solo para ese proceso:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
RAG_BACKEND=oci_vector_store \
OCI_VECTOR_STORE_ENABLED=true \
OCI_VECTOR_STORE_ID="<vector-store-id>" \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 127.0.0.1 --port 8091

# En otra terminal:
curl -sS http://127.0.0.1:8091/health
curl -sS -X POST http://127.0.0.1:8091/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_rag_migracion","query":"requisitos para alta de vehículo"}'

# Verificar que producción sigue intacta
curl -sS http://127.0.0.1:8090/health
```

5. Cuando funcione, actualizar `.env` y reiniciar el proceso del `8090`:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
kill $(cat logs/uvicorn.pid) 2>/dev/null || true
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid
curl -sS http://localhost:8090/health
```

6. **Rollback inmediato:** regresar `RAG_BACKEND=legacy` (y `OCI_VECTOR_STORE_ENABLED=false`) y reiniciar el proceso. El chatbot vuelve al comportamiento actual sin perder PostgreSQL ni el generador.

---

## 8. Operación diaria, costos y consideraciones

### Operación

- **Subir documentos nuevos:** consola → bucket → Upload; luego **Perform Data Sync** (o esperar el schedule).
- **Revisar ingesta:** pestaña **Files** del Vector Store; logs/estadísticas con `vector-store-connector-ingestion-logs-collection` y `vector-store-connector-stats`.
- **Monitorear calidad:** probar preguntas reales en español; si no recupera bien, revisar formato de documentos, prefijos, chunking y cantidad de archivos.
- **Límites:** hasta 5 conectores activos por Vector Store; archivos ≤ 100 MB (ruta documentos); validar formatos y límites en tu tenancy.
- **Respaldos:** el bucket es la fuente de verdad; mantén versionado/copia de los documentos originales.

### Costos aproximados (lista oficial EE.UU., verificar en Oracle Cloud Price List)

| SKU | Precio referencia | Unidad |
|---|---:|---|
| Vector Store Storage | $0.0042 | GB-hora (~$3.07/GB-mes) |
| Vector Store Retrieval | $0.20 | 1,000 requests |
| Embed Cohere on-demand | $0.001 | 10,000 transacciones (caracteres) |
| Object Storage | aparte | GB/mes + requests |

- No se usa OCU para esto; on-demand se factura por uso y dedicado por AI unit-hour.
- El Vector Store gestionado usa un modelo de embeddings **administrado por el servicio**; no requiere ni acepta tu endpoint dedicado de chat para embeddings.
- Revisa Cost/Usage si la ingesta factura embeddings aparte (la lista tiene SKU separado; la doc no aclara si está incluido en el precio del Vector Store).

### Limitaciones / puntos a validar con OCI

1. Permisos IAM del Instance Principal actual no alcanzan para Vector Stores/Connectores/buckets; hay que gestionarlos.
2. La disponibilidad exacta de Vector Stores/Files/Connectors en `us-phoenix-1` debe confirmarse en la consola de la tenancy; alternativa soportada: `us-chicago-1` (región de referencia de tutoriales).
3. El endpoint exacto de búsqueda debe copiarse de la pestaña **How to use** del Vector Store (variantes con/sin `/20231130`).
4. `DOCX` no está documentado para ingestión gestionada: convertir a PDF/TXT/MD.
5. La sincronización de nuevos archivos es manual o programada; no automática por evento.
6. El modelo interno de embeddings del Vector Store no es seleccionable; validar calidad en español con documentos reales.

---

## 9. Checklist de implementación

- [ ] Confirmar con administrador OCI: compartimento, bucket, disponibilidad de Vector Stores en `us-phoenix-1` (o región alternativa), y policies IAM.
- [ ] Crear Dynamic Group de `qrobotapp01` y aplicar policies para `generative-ai-family` (y connector/bucket si aplica).
- [ ] Crear bucket en consola y subir documentos en formatos soportados.
- [ ] Crear Vector Store (Unstructured data) en consola y copiar su ID y endpoint base.
- [ ] Crear Data Sync Connector bucket → Vector Store y ejecutar Perform Data Sync; validar en Files y Try semantic search.
- [ ] Configurar schedule (opcional) vía CLI/SDK o documentar el sync manual.
- [ ] Probar búsqueda desde la VM con Instance Principal (`requests` + `oci` signer o `openai` + `oci-genai-auth`).
- [ ] Implementar `RAG_BACKEND` + `nodes/retrieval_oci_vector_store.py` + dispatcher en `qdrant_context_retrieval_node.py`.
- [ ] Probar en stateless y puerto 8091; luego activar en `.env` y reiniciar 8090.
- [ ] Verificar `POST /chat` con `metadata.scenario=oci_vector_store` y `num_contexts > 0`.
- [ ] Documentar flujo de carga/sync para el equipo y plan de rollback (`RAG_BACKEND=legacy`).

---

## 10. Referencias oficiales

- Vector Stores: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-stores.htm
- Crear Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/create-vector-store.htm
- Uso/API del Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/use-vector-store.htm
- Vector Stores API: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-stores-api.htm
- Files API: https://docs.oracle.com/en-us/iaas/Content/generative-ai/files.htm
- Vector Store Files: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-files.htm
- File Batches: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-file-batches.htm
- Conectores: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-connectors.htm
- Sincronizar datos: https://docs.oracle.com/en-us/iaas/Content/generative-ai/sync-data-vector-store.htm
- Metadata en Object Storage: https://docs.oracle.com/en-us/iaas/Content/generative-ai/add-metadata-object-storage.htm
- Permisos Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-permissions.htm
- Permisos conector: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-connector-permissions.htm
- Autenticación GenAI: https://docs.oracle.com/en-us/iaas/Content/generative-ai/oci-genai-auth.htm
- Tutorial API keys (ejemplo endpoint): https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-api-key-tutorial.htm
- Regiones agentic: https://docs.oracle.com/en-us/iaas/Content/generative-ai/agentic-regions.htm
- Cohere Embed 4: https://docs.oracle.com/en-us/iaas/Content/generative-ai/cohere-embed-4.htm
- Generative AI Agents (alternativa): https://docs.oracle.com/en-us/iaas/Content/generative-ai-agents/overview.htm
- Límites/formatos RAG Object Storage: https://docs.oracle.com/en-us/iaas/Content/generative-ai-agents/RAG-tool-object-storage-guidelines.htm
- CLI vector-store-connector: https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/generative-ai/vector-store-connector.html
- CLI vector-store-connector-file-sync: https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/generative-ai/vector-store-connector-file-sync.html
- Precios: https://www.oracle.com/cloud/price-list/
- SDKs muestras: https://github.com/oracle-samples/oci-genai-auth-python · https://github.com/oracle-samples/oci-openai
