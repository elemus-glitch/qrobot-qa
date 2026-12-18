# RAG con OCI + respaldo local

El chatbot ahora tiene un nodo de retrieval desacoplado del generador. El LLM
sigue siendo **OCI Generative AI Phoenix** (`generator_node.py` no cambió);
solo cambia de dónde se obtiene el contexto documental.

## Backends (`RAG_BACKEND`)

| Backend | Descripción | Requisitos |
|---|---|---|
| `oci_vector_store` | Búsqueda semántica contra un Vector Store de OCI Generative AI (`POST .../vector_stores/{id}/search`). **Backend por defecto.** No lee archivos locales. | `OCI_VECTOR_STORE_ENABLED=true`, `OCI_VECTOR_STORE_ID`, endpoint, policy IAM |
| `local` | TF-IDF sobre los JSON canónicos de `produccion/tramites/` (18 trámites, 9 chunks c/u). Solo opt-in para pruebas/desarrollo. | Nada externo |
| `oci_object_storage` | Lista/descarga documentos de un bucket de OCI Object Storage y hace ranking TF-IDF local. Soporta `.txt`, `.md`, `.json`, `.html`, `.pdf`. | `OCI_OBJECT_STORAGE_ENABLED=true`, namespace, bucket, policy IAM |
| `legacy` | Sin contexto documental (comportamiento anterior). | — |

Si el backend OCI falla o devuelve vacío y `RAG_FALLBACK_LOCAL=true`, se usa
automáticamente el índice local de trámites. En producción está en `false`.
El resultado incluye en `metadata.retrieval` el backend usado, escenario de
retrieval y posible fallback.

## Variables principales (`.env`)

```ini
RAG_BACKEND=oci_vector_store
RAG_TOP_K=5
RAG_MAX_CONTEXT_CHARS=6000
RAG_FALLBACK_LOCAL=false

# OCI Vector Store
OCI_VECTOR_STORE_ENABLED=true
OCI_VECTOR_STORE_ID=<vector-store-id>
OCI_VECTOR_STORE_ENDPOINT=https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1
OCI_VECTOR_STORE_TOP_K=10
OCI_VECTOR_STORE_TIMEOUT=30
OCI_VECTOR_STORE_USE_FILTERS=false

# OCI Object Storage
OCI_OBJECT_STORAGE_ENABLED=false
OCI_OBJECT_STORAGE_NAMESPACE=axk1pncficnt
OCI_OBJECT_STORAGE_BUCKET=
OCI_OBJECT_STORAGE_PREFIX=
OCI_OBJECT_STORAGE_REGION=us-phoenix-1
OCI_OBJECT_STORAGE_REFRESH_SECONDS=300
OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES=20971520
```

`TRAMITES_DIR` apunta por defecto a `produccion/tramites/` y solo se usa con
el backend `local` o en los scripts de preparación de documentos; el backend
`oci_vector_store` no lee archivos locales.

## Preparar y subir documentos a OCI

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph

# Genera un .md por trámite + manifest en produccion/oci_rag_documents/
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py

# Opcional: subir los .md al bucket configurado (Instance Principal)
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py --upload
```

Pasos en la consola de OCI (cuando IAM/tenancy estén listos):

1. **Storage → Object Storage → Buckets**: crear bucket y subir los documentos
   (o usar `--upload`).
2. **Analytics & AI → AI Services → Generative AI → Vector stores**:
   crear Vector Store con **Unstructured data** y copiar su ID y endpoint.
3. En el Vector Store, pestaña **Data sync connectors**: crear conector hacia el
   bucket/prefijo, ejecutar **Perform Data Sync** y verificar en **Files**.
4. Configurar en `.env`:
   `RAG_BACKEND=oci_vector_store`, `OCI_VECTOR_STORE_ENABLED=true`,
   `OCI_VECTOR_STORE_ID=<id>`, endpoint de la pestaña *How to use*.
5. Reiniciar `uvicorn` en el puerto 8090.

> La VM usa Instance Principal. El Dynamic Group necesita permisos sobre
> `generative-ai-family` (y el conector `generativeaivectorconnector` lectura
> sobre `object-family`). El endpoint dedicado de chat
> (`qrobot.pe.inference...`) no sirve para Vector Store; usar el endpoint
> regional de inferencia/gestión.

## Probar sin tocar el puerto 8090

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph

# Solo router + retrieval + prompt (sin llamar al LLM)
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py \
  --no-generator "cuanto cuesta dar de baja un vehiculo"

# Pipeline completo en memoria (sin checkpointer PostgreSQL)
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py \
  "cuanto cuesta la tenencia en Queretaro"

# Prueba de otro backend por variables de entorno
RAG_BACKEND=oci_vector_store OCI_VECTOR_STORE_ENABLED=true \
OCI_VECTOR_STORE_ID="<id>" \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py --no-generator \
  "requisitos para alta de vehiculo"
```

## Tests

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_rag_local.py

# E2E real (GLiNER2 + OCI Phoenix)
RUN_E2E_TESTS=1 /opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_e2e_pipeline.py
```

## Rollback

- Volver a `RAG_BACKEND=legacy` para desactivar el RAG documental.
- O mantener `RAG_BACKEND=local` para usar los trámites incluidos en el repo.
- `generator_node.py`, `api/main.py`, `api/endpoints/chat.py` y `api/models.py`
  conservan el contrato actual del puerto 8090 y Botmaker.
