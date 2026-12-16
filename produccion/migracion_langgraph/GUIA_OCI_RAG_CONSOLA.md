# Guía completa: RAG con OCI desde la consola (bucket + Vector Store)

> **Objetivo:** que todos los documentos del RAG vivan en Oracle Cloud Infrastructure (OCI), se suban desde la consola al bucket de Object Storage, se indexen en un **Vector Store** de OCI Generative AI mediante un **Data Sync Connector**, y que el chatbot los consulte en tiempo de ejecución a través de la API de búsqueda del Vector Store.
>
> **Proyecto:** `/home/opc/qrobot-qa/produccion/migracion_langgraph`
> **Servidor:** `qrobotapp01` (`10.0.35.195`, VM en `mx-queretaro-1`)
> **Región recomendada para Generative AI / Vector Store / bucket:** `us-phoenix-1`
> **Namespace de Object Storage de la tenancy:** `axk1pncficnt`
> **Fecha:** 2026-12-15

---

## 0. Cómo funciona la arquitectura final

```text
┌──────────────────────────────┐
│ Consola OCI: Object Storage  │
│ Bucket: qrobot-rag-tramites  │
│ Prefijo: tramites/*.md       │  ← aquí viven los documentos (fuente de verdad)
└──────────────┬───────────────┘
               │ Data Sync Connector (manual o programado)
               ▼
┌──────────────────────────────┐
│ OCI Generative AI            │
│ Vector Store: qrobot-rag     │  ← chunks + embeddings gestionados por OCI
└──────────────┬───────────────┘
               │ POST .../vector_stores/{id}/search
               ▼
┌──────────────────────────────┐
│ FastAPI / LangGraph (:8090)  │
│ qdrant_context_retrieval_node│  ← RAG_BACKEND=oci_vector_store
│        ↓                     │
│ context_builder_node         │
│        ↓                     │
│ generator_node (OCI Phoenix) │  ← LLM dedicado externo de Oracle
└──────────────────────────────┘
```

Puntos clave:

- **El modelo de OCI no lee el bucket directamente.** El bucket es la fuente de documentos; el **Vector Store** es el índice que hace la búsqueda semántica; el chatbot consulta el Vector Store, arma el prompt con los fragmentos recuperados y llama al modelo de OCI Phoenix que ya está configurado.
- Los archivos locales de `produccion/tramites/` son **solo una plantilla** para generar los documentos iniciales que se subirán a OCI. En operación normal el RAG debe usar `RAG_BACKEND=oci_vector_store` y `RAG_FALLBACK_LOCAL=false`.
- La sincronización bucket → Vector Store es **manual** (botón **Perform Data Sync**) o **programada** (por API/CLI/SDK); no se dispara automáticamente al subir un archivo.

---

## 1. Prerrequisitos y permisos

### 1.1 Datos que necesitas tener a mano

| Dato | Dónde obtenerlo | Valor actual / ejemplo |
|---|---|---|
| Compartment OCID | Consola → Identity & Security → Compartments, o `/etc/qrobot/phoenix.json` | `ocid1.compartment.oc1..aaaaaaaatecot5ogai2h5oteyvumnsyduxqsthcw7waae4clm3gjixxs57qq` |
| OCID de la instancia `qrobotapp01` | Consola → Compute → Instances → `qrobotapp01` → OCID | `ocid1.instance...` |
| Namespace de Object Storage | Consola → Object Storage, o `qrobot-oci os ns get` | `axk1pncficnt` |
| Región | Consola (esquina superior derecha) | `us-phoenix-1` para Generative AI/Vector Store (recomendado también para el bucket) |

> **Región:** la VM está en `mx-queretaro-1`, pero el endpoint de Generative AI y el namespace funcionan contra `us-phoenix-1`. Para evitar problemas de compatibilidad del conector, crea el bucket y el Vector Store en **`us-phoenix-1`**. El código de la app tiene por defecto `OCI_OBJECT_STORAGE_REGION=us-phoenix-1` y el endpoint regional de inferencia de Phoenix.

### 1.2 Permisos del usuario que opera la consola

El usuario que hará los pasos en consola necesita, en el compartimento del proyecto:

- **Object Storage:** crear buckets y subir/borrar objetos (`manage buckets`, `manage objects` o `manage object-family`).
- **Generative AI / Vector Stores:** crear/gestionar Vector Store, conectores y archivos:
  - `manage generative-ai-vector-store`
  - `manage generative-ai-vectorstore-connector`
  - `manage generative-ai-vectorstore-file`
  - `manage generative-ai-file`
  - `manage generative-ai-project` (para Files API)
  - o de forma amplia en un compartimento de proyecto: `manage generative-ai-family`.
- **IAM:** si hay que crear el Dynamic Group/Policies, un administrador de IAM.

Si no tienes estos permisos, pídelos al administrador de la tenancy antes de continuar. Los errores típicos por falta de permisos son `NotAuthorizedOrNotFound` y `NamespaceNotFound`.

### 1.3 Permisos para que la VM y el conector funcionen (IAM)

Esto lo hace un administrador de OCI (o tú si tienes permisos de IAM).

#### a) Dynamic Group para la VM `qrobotapp01`

Consola: **Identity & Security → Domains → Default → Dynamic Groups → Create Dynamic Group**.

- Nombre: `qrobot-vm-dg`
- Regla (usar el OCID real de la instancia):

```text
all {instance.id = '<OCID_DE_LA_INSTANCIA_qrobotapp01>'}
```

Alternativa por compartimento:

```text
all {instance.compartment.id = '<COMPARTMENT_OCID>'}
```

#### b) Policy para que la VM consulte el Vector Store

Consola: **Identity & Security → Policies → Create Policy**.

- Nombre: `qrobot-rag-policy`
- Compartment: el compartimento del proyecto.
- Política recomendada (cubre Vector Store, búsqueda, chat y embeddings):

```text
allow dynamic-group qrobot-vm-dg to use generative-ai-family in compartment <NOMBRE_DEL_COMPARTIMENTO>
```

Si quieres mínimo privilegio, valida primero con Policy Simulator y luego prueba:

```text
allow dynamic-group qrobot-vm-dg to read generative-ai-vector-store in compartment <NOMBRE_DEL_COMPARTIMENTO>
allow dynamic-group qrobot-vm-dg to read generative-ai-vectorstore-file in compartment <NOMBRE_DEL_COMPARTIMENTO>
```

> La VM ya tiene permisos para el endpoint dedicado de chat (`/etc/qrobot/phoenix.json`). Esta policy agrega lo necesario para Vector Stores.

#### c) Policy para que el conector lea el bucket

El conector usa el principal `generativeaivectorconnector`. Crea otra política en el compartimento del bucket:

```text
allow any-user to read object-family in compartment <NOMBRE_DEL_COMPARTIMENTO>
where ALL {request.principal.type='generativeaivectorconnector'}
```

Si la tenancy no permite `any-user`, usa un Dynamic Group para el conector:

```text
all {resource.type='generativeaivectorconnector', resource.compartment.id='<COMPARTMENT_OCID>'}
```

y la política:

```text
allow dynamic-group <connector-dynamic-group> to read object-family in compartment <NOMBRE_DEL_COMPARTIMENTO>
```

> Los cambios de IAM pueden tardar unos minutos en propagarse.

#### d) Política extra solo si vas a usar el backend `oci_object_storage`

Si además quieres que la app descargue documentos directamente del bucket:

```text
allow dynamic-group qrobot-vm-dg to read buckets in compartment <NOMBRE_DEL_COMPARTIMENTO>
allow dynamic-group qrobot-vm-dg to read objects in compartment <NOMBRE_DEL_COMPARTIMENTO>
where target.bucket.name = 'qrobot-rag-tramites'
```

### 1.4 Verificar permisos desde la VM (opcional pero recomendado)

Desde la VM usa siempre el wrapper `qrobot-oci` (Instance Principal, región Phoenix):

```bash
/usr/local/bin/qrobot-oci os ns get
# Debe devolver: {"data": "axk1pncficnt"}

/usr/local/bin/qrobot-oci generative-ai vector-store-connector-collection \
  list-vector-store-connectors \
  --compartment-id "<COMPARTMENT_OCID>" --all
```

Si devuelve `NotAuthorizedOrNotFound`, faltan políticas o aún no se propagan.

---

## 2. Preparar los documentos que se subirán (plantilla → archivos para OCI)

Los documentos iniciales se generan desde los JSON canónicos de `produccion/tramites/` (18 trámites × 9 secciones):

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py
```

Esto crea en `produccion/oci_rag_documents/`:

- Un archivo Markdown por trámite: `veh-alta-nuevo.md`, `veh-baja.md`, `veh-refrendo-tenencia.md`, etc.
- `manifest.json` (solo referencia local; **no hace falta subirlo** al bucket).

Ejemplo del contenido generado (`veh-baja.md`):

```markdown
# Baja del Registro de Vehículo en el Padrón Vehicular Estatal

## descripcion
...

## costo
Costo de Baja ...: Auto $0 MXN, Moto $0 MXN.

## contacto
...

## requisitos_presencial
...
```

Revisa la carpeta antes de subirla:

```bash
ls -la /home/opc/qrobot-qa/produccion/oci_rag_documents
```

> Los archivos de `produccion/tramites/*.json` quedan únicamente como plantilla fuente. Una vez que todo viva en OCI y el backend sea `oci_vector_store`, el runtime no consulta esos JSON para recuperar contexto.

**Formatos aceptados por la ingestión gestionada de OCI** (guía oficial de Object Storage para RAG):

| Formato | Extensión | Límite | Notas |
|---|---|---|---|
| PDF | `.pdf` | ≤ 100 MB | PDFs con contraseña fallan |
| Texto | `.txt` | ≤ 100 MB | UTF-8 recomendado |
| Markdown | `.md` | ≤ 100 MB | Imágenes ignoradas |
| HTML | `.html` | ≤ 100 MB | Solo contenido visible |
| JSON | `.json` | ≤ 100 MB | UTF-8; evitar anidamiento excesivo |

- **DOCX no está documentado**: si tienes `.docx`, conviértelo a PDF/TXT/MD antes de subirlo.
- No subas `manifest.json` junto con los documentos si no quieres que también se indexe como documento.

---

## 3. Paso 1 en consola: crear el bucket de Object Storage

1. En la consola de OCI selecciona la región **`us-phoenix-1`** (esquina superior derecha).
2. Abre el menú de navegación → **Storage → Object Storage & Archive Storage → Buckets**.
3. Verifica que estás en el **compartment** correcto.
4. Pulsa **Create Bucket**.
5. Completa:
   - **Bucket name:** `qrobot-rag-tramites` (o el nombre que prefieras; anótalo).
   - **Compartment:** el compartimento del proyecto.
   - **Default Storage Tier:** `Standard`.
   - **Encryption:** `Encrypt using Oracle-managed keys` (por defecto).
   - **Versioning:** opcional (recomendado activarlo si quieres conservar versiones de documentos).
6. Pulsa **Create**.
7. Entra al bucket y confirma que aparece en la lista.

### 3.1 Crear la “carpeta” lógica `tramites/`

Object Storage no tiene carpetas reales, pero el conector trabaja con prefijos. Desde la página del bucket:

1. Pulsa **Create Folder** (o **Objects → Create Folder**).
2. Nombre: `tramites`
3. Pulsa **Create**.

La ruta final de los documentos será `tramites/veh-baja.md`, etc.

### 3.2 Subir los documentos desde la consola

1. Dentro del bucket, entra a la carpeta/prefijo `tramites/`.
2. Pulsa **Upload**.
3. En el diálogo:
   - Arrastra o selecciona **todos los archivos `.md`** de `produccion/oci_rag_documents/` (no selecciones `manifest.json`).
   - Deja la opción de sobrescribir habilitada si vas a actualizar documentos existentes.
4. Pulsa **Upload** y espera a que termine.
5. Verifica que los objetos aparezcan listados:

```text
tramites/veh-alta-nuevo.md
tramites/veh-alta-usado.md
tramites/veh-baja.md
...
```

Ruta de ejemplo: `oci://qrobot-rag-tramites@axk1pncficnt/tramites/veh-baja.md`.

### 3.3 (Opcional) Subir por CLI en lugar de consola

Si prefieres automatizar la subida desde la VM (mismos resultados que la consola):

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
export OCI_OBJECT_STORAGE_NAMESPACE=axk1pncficnt
export OCI_OBJECT_STORAGE_BUCKET=qrobot-rag-tramites
export OCI_OBJECT_STORAGE_PREFIX=tramites
export OCI_OBJECT_STORAGE_REGION=us-phoenix-1

/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/prepare_oci_rag_documents.py --upload
```

Requiere que la VM tenga la política `read buckets`/`manage objects` correspondiente. Si no la tiene, usa la consola (sección 3.2).

---

## 4. Paso 2 en consola: crear el Vector Store

1. En la consola de OCI (región `us-phoenix-1`) abre:
   **Analytics & AI → AI Services → Generative AI → Vector stores**.
2. Pulsa **Create vector store**.
3. Completa el formulario:
   - **Name:** `qrobot-tramites-rag` (debe empezar con letra o `_`, 1–255 caracteres).
   - **Description:** `Documentos de trámites vehiculares de Querétaro`.
   - **Compartment:** el compartimento del proyecto.
   - **Data Source Type:** **Unstructured data** (importante: no elijas *Structured data*; eso crea un Semantic Store para NL2SQL y no sirve para RAG de documentos).
   - **Expiration policy:** inactividad entre 1 y 365 días. El valor por defecto es 100 días; puedes dejar el default o ampliarlo si quieres que el índice no expire pronto.
   - **Metadata:** opcional (hasta 16 pares clave-valor a nivel de Vector Store). No es obligatorio para este flujo.
4. Pulsa **Create**.
5. Espera a que el estado pase de `in_progress` a **`completed`** (o estado activo/disponible; refresca la página).
6. Abre el Vector Store creado y localiza:
   - **Vector Store ID** (cópialo completo; lo necesitarás en `.env` como `OCI_VECTOR_STORE_ID`).
   - La pestaña **How to use**: copia el **endpoint base** de búsqueda que muestre tu tenancy. Debe ser similar a:

```text
https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1
```

   > No uses el endpoint dedicado de chat (`https://qrobot.pe.inference.generativeai.us-phoenix-1.oci.oraclecloud.com`) para Vector Store: ese endpoint es solo para el modelo dedicado y devuelve 404 en rutas de vector stores.

7. Anota también el **namespace** (`axk1pncficnt`) y el **bucket** (`qrobot-rag-tramites`).

---

## 5. Paso 3 en consola: crear el Data Sync Connector (bucket → Vector Store)

1. Dentro del Vector Store, abre la pestaña **Data sync connectors**.
2. Pulsa **Create data sync connector**.
3. Completa:
   - **Name:** `qrobot-tramites-connector`.
   - **Description:** `Sincroniza los documentos de trámites desde Object Storage`.
   - **Compartment:** el compartimento del proyecto.
   - **Bucket:** selecciona `qrobot-rag-tramites` (y el compartment donde está).
   - Selecciona la carpeta/prefijo `tramites/` (o los archivos deseados; la consola lista hasta 1000 archivos/carpetas).
   - Si la consola muestra opción de programación/schedule, déjala deshabilitada por ahora para hacer una sincronización manual inicial.
4. Pulsa **Create**.
5. Espera a que el conector quede en estado **`ACTIVE`**.
6. Ejecuta la primera sincronización manual:
   - En la página del conector/Vector Store busca **Data sync** o **Perform Data Sync** y pulsa **Perform** / **Sync now**.
   - O si no aparece en consola, hazlo por CLI (sección 5.2).
7. Monitorea el estado en la pestaña **Files** del Vector Store y en la página del conector:
   - Espera a que el estado pase a completado/`SUCCEEDED`.
   - Revisa que los archivos aparezcan indexados y sin errores (`failed`/`unsupported` en 0).
   - Si algún archivo falla, revisa el log de ingesta por archivo.
8. Prueba la búsqueda semántica desde la consola:
   - En la pestaña **Details** del Vector Store, entra a **Storage Used → Try semantic search** (o botón equivalente **Try semantic search**).
   - Escribe por ejemplo: `¿Cuánto cuesta dar de baja un vehículo en Querétaro?`
   - Deberías ver fragmentos recuperados con nombre de archivo y score. Esto confirma que el bucket → Vector Store ya está funcionando antes de tocar la app.

### 5.1 Qué pasa cuando subes documentos nuevos o los actualizas

- **Sincronización manual:** cada vez que subas/modifiques/elimines archivos en el bucket, vuelve al Vector Store/Conector y pulsa **Perform Data Sync** (o ejecuta el sync manual por CLI). El conector detecta altas, actualizaciones y borrados.
- **Sincronización programada:** se configura con `ScheduleIntervalConfig` (`HOURLY`/`DAILY` + intervalo) o `ScheduleCronConfig` (`cronExpression`). Si tu consola no muestra la programación al crear/editar el conector, configúrala por CLI/SDK (sección 5.2). No hay trigger automático por evento al subir un objeto.
- Máximo **5 conectores activos** por Vector Store.
- La metadata añadida/modificada después de un sync no se refleja hasta el siguiente sync.

### 5.2 Comandos CLI de apoyo (crear conector con schedule / sync manual)

Usa `/usr/local/bin/qrobot-oci` (Instance Principal). Sustituye los IDs por los que copiaste de la consola:

```bash
export COMPARTMENT_ID="<COMPARTMENT_OCID>"
export VECTOR_STORE_ID="<VECTOR_STORE_ID>"
export CONNECTOR_ID="<CONNECTOR_OCID>"
export BUCKET="qrobot-rag-tramites"
export NAMESPACE="axk1pncficnt"
```

Crear la configuración de Object Storage:

```bash
cat > /tmp/oss-config.json <<JSON
{
  "type": "OBJECT_STORAGE_FILES",
  "storageConfigList": [
    {
      "namespace": "$NAMESPACE",
      "bucketName": "$BUCKET",
      "prefixList": ["tramites/"]
    }
  ]
}
JSON
```

Crear conector con sincronización diaria (si no lo creaste en consola):

```bash
/usr/local/bin/qrobot-oci generative-ai vector-store-connector \
  create-vector-store-connector-schedule-interval-config \
  --compartment-id "$COMPARTMENT_ID" \
  --vector-store-id "$VECTOR_STORE_ID" \
  --display-name "qrobot-tramites-daily" \
  --configuration file:///tmp/oss-config.json \
  --schedule-config-frequency DAILY \
  --schedule-config-interval 1 \
  --schedule-config-state ENABLED
```

Forzar sincronización manual (si no usas la consola):

```bash
/usr/local/bin/qrobot-oci generative-ai vector-store-connector-file-sync create \
  --vector-store-connector-id "$CONNECTOR_ID" \
  --display-name "sync-manual-001"
```

Listar conectores, syncs, logs y estadísticas:

```bash
/usr/local/bin/qrobot-oci generative-ai vector-store-connector-collection \
  list-vector-store-connectors \
  --compartment-id "$COMPARTMENT_ID" --all

/usr/local/bin/qrobot-oci generative-ai vector-store-connector-file-sync-collection \
  list-vector-store-connector-file-syncs \
  --compartment-id "$COMPARTMENT_ID" \
  --vector-store-connector-id "$CONNECTOR_ID" --all

/usr/local/bin/qrobot-oci generative-ai vector-store-connector-ingestion-logs-collection \
  list-vector-store-connector-ingestion-logs \
  --vector-store-connector-id "$CONNECTOR_ID" --all

/usr/local/bin/qrobot-oci generative-ai vector-store-connector-stats get \
  --vector-store-connector-id "$CONNECTOR_ID"
```

> Si algún subcomando cambia entre versiones del CLI, ejecuta `--help` sobre el grupo correspondiente. El CLI instalado es 3.97.1 (`/opt/qrobot/venv/bin/oci`); no uses el `oci` del PATH (`/home/opc/bin/oci`), que no tiene configuración.

### 5.3 Alternativa: subir archivos directo al Vector Store por Files API (sin bucket)

La consola documentada para carga directa usa **bucket + data sync connector**. Si algún día necesitas subir archivos sueltos sin bucket, la API documentada es:

1. `POST {endpoint}/files` (multipart `file`, `purpose=assistants`, header `OpenAI-Project: <project ocid>`).
2. `POST {endpoint}/vector_stores/{vector_store_id}/file_batches` con `{"file_ids": ["file_..."]}` (o `files`).
3. Consultar `GET /vector_stores/{id}/file_batches/{batch_id}` hasta `completed`, verificando `file_counts`.

Para el flujo de “subir desde la consola”, quédate con **bucket + connector** (secciones 3–5).

---

## 6. Paso 4: probar la búsqueda del Vector Store desde la VM

Antes de cambiar la app, valida que la VM puede consultar el Vector Store con Instance Principal. Ajusta el endpoint si tu pestaña **How to use** muestra otro:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
export VECTOR_STORE_ID="<VECTOR_STORE_ID>"
export OCI_VECTOR_STORE_ENDPOINT="https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1"
export COMPARTMENT_ID="<COMPARTMENT_OCID>"

/opt/qrobot/conda/opc/envs/asistente-uia/bin/python - <<'PY'
import json, os, requests, oci

endpoint = os.environ["OCI_VECTOR_STORE_ENDPOINT"].rstrip("/")
store_id = os.environ["VECTOR_STORE_ID"]
compartment_id = os.environ["COMPARTMENT_ID"]
signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()

r = requests.post(
    f"{endpoint}/vector_stores/{store_id}/search",
    json={
        "query": "¿Cuáles son los requisitos para dar de alta un vehículo nuevo?",
        "max_num_results": 5,
    },
    headers={
        "Content-Type": "application/json",
        "opc-compartment-id": compartment_id,
    },
    auth=signer,
    timeout=30,
)
print("HTTP", r.status_code)
print(json.dumps(r.json(), ensure_ascii=False, indent=2)[:4000])
PY
```

Respuesta esperada (resumida):

```json
{
  "object": "vector_store.search_results.page",
  "data": [
    {
      "file_id": "file_...",
      "filename": "veh-alta-nuevo.md",
      "score": 0.89,
      "content": [{"type": "text", "text": "..."}]
    }
  ]
}
```

Errores típicos en este paso:

| Error | Causa / solución |
|---|---|
| `401`/`403`/`NotAuthorizedOrNotFound` | Falta policy `use generative-ai-family` para `qrobot-vm-dg` o no se ha propagado |
| `404 Entity with key <id> not found` | `VECTOR_STORE_ID` incorrecto o el store aún está `in_progress` |
| `404` en la URL | Endpoint incorrecto: usa el de la pestaña **How to use** (no el endpoint dedicado `qrobot.pe.inference...`) |
| `data: []` | El connector aún no terminó el sync o los archivos fallaron; revisa Files/logs |

También puedes probar con el script del proyecto sin tocar el puerto 8090:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
RAG_BACKEND=oci_vector_store \
OCI_VECTOR_STORE_ENABLED=true \
OCI_VECTOR_STORE_ID="$VECTOR_STORE_ID" \
OCI_VECTOR_STORE_ENDPOINT="$OCI_VECTOR_STORE_ENDPOINT" \
RAG_FALLBACK_LOCAL=false \
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python scripts/check_rag.py --no-generator \
  "cuanto cuesta dar de baja un vehiculo"
```

Debe salir `"backend_used": "oci_vector_store"`, `"retrieval_scenario": "escenario_1_directo"` y `"num_contexts"` mayor a 0.

---

## 7. Paso 5: conectar el chatbot al Vector Store (dejar de usar archivos locales)

Edita `/home/opc/qrobot-qa/produccion/migracion_langgraph/.env`:

```ini
# Desactivar RAG local: todo el contexto debe venir de OCI
RAG_BACKEND=oci_vector_store
RAG_FALLBACK_LOCAL=false
RAG_TOP_K=5
RAG_MAX_CONTEXT_CHARS=6000

# Vector Store
OCI_VECTOR_STORE_ENABLED=true
OCI_VECTOR_STORE_ID=<VECTOR_STORE_ID>
OCI_VECTOR_STORE_ENDPOINT=https://inference.generativeai.us-phoenix-1.oci.oraclecloud.com/20231130/openai/v1
OCI_VECTOR_STORE_TOP_K=10
OCI_VECTOR_STORE_TIMEOUT=30
OCI_VECTOR_STORE_USE_FILTERS=false

# Generación (sin cambios; endpoint dedicado Phoenix)
OCI_PHOENIX_CONFIG_PATH=/etc/qrobot/phoenix.json
OCI_MAX_TOKENS=500
OCI_TEMPERATURE=0.2
```

Notas:

- `OCI_VECTOR_STORE_ENDPOINT`: usa exactamente el que copiaste de **How to use**; si tu tenancy usa la variante sin `/20231130`, cámbialo.
- `OCI_VECTOR_STORE_USE_FILTERS=false`: déjalo en `false` al inicio. Si después quieres filtrar por `tramite_id` u otro atributo de metadata, actívalo solo cuando los documentos tengan esa metadata cargada en el Vector Store.
- `RAG_FALLBACK_LOCAL=false`: garantiza que si OCI falla **no** se consulte el índice local; el chatbot responderá con el prompt de “sin contexto” en lugar de usar archivos locales.
- `TRAMITES_DIR` ya no se usa para recuperar contexto en este modo; puedes conservar `produccion/tramites/` como plantilla o eliminarla cuando ya no la necesites. La app sigue funcionando aunque no exista esa carpeta (usará el nombre de archivo/ID como título si no hay mapa local).

### 7.1 Reiniciar el servicio del puerto 8090

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
kill $(cat logs/uvicorn.pid) 2>/dev/null || true
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid
sleep 4
curl -sS http://localhost:8090/health
```

### 7.2 Probar el chatbot usando OCI

```bash
curl -sS --max-time 60 -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_oci_rag","query":"cuanto cuesta dar de baja un vehiculo"}'
```

Respuesta esperada (fragmento):

```json
{
  "response": "El costo de dar de baja ... es de $0 MXN ...",
  "metadata": {
    "scenario": "escenario_1_directo",
    "intent": "tramite",
    "target_json": "veh-baja.json",
    "num_contexts": 2,
    "rag_backend": "oci_vector_store",
    "retrieval": {
      "backend": "oci_vector_store",
      "backend_used": "oci_vector_store",
      "requested_backend": "oci_vector_store",
      "num_contexts": 2
    }
  }
}
```

Verifica en logs que la búsqueda salió a OCI:

```bash
tail -n 40 /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.log
# Busca: [RETRIEVAL_OCI_VS] scenario=... contexts=...
```

Prueba también desde la red:

```bash
curl -sS http://10.0.35.195:8090/health
```

---

## 8. Operación: cómo agregar, actualizar o borrar documentos

### Agregar un documento nuevo

1. (Opcional si es un trámite nuevo) agrega el JSON canónico o prepara un `.md`/`.txt`/`.pdf`/`.html`/`.json` con la información.
2. En consola: **Storage → Object Storage → Buckets → qrobot-rag-tramites → tramites/** → **Upload**.
3. En el Vector Store: **Data Sync Connectors → tu conector → Perform Data Sync** (o espera la siguiente ejecución programada).
4. Revisa **Files** y los logs de ingesta hasta que el archivo esté `completed`.
5. Prueba con una pregunta en `Try semantic search` o directamente en `POST http://localhost:8090/chat`.

### Actualizar un documento

1. Sube la nueva versión al bucket con el mismo nombre (sobrescribir).
2. Ejecuta **Perform Data Sync**.
3. Verifica que el sync reporte `updated`.

### Borrar un documento

1. Elimina el objeto del bucket.
2. Ejecuta **Perform Data Sync**; el conector detecta el borrado y lo refleja en el Vector Store.

### Verificar errores de ingesta

- Consola: pestaña **Files** del Vector Store y estado/logs del conector.
- CLI: `vector-store-connector-ingestion-logs-collection list-vector-store-connector-ingestion-logs` y `vector-store-connector-stats get`.
- Causas comunes: extensión no soportada (DOCX), PDF con contraseña, archivo > 100 MB, falta de policy de lectura del bucket para `generativeaivectorconnector`.

---

## 9. Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| No aparece **Vector stores** en la consola | Región incorrecta o servicio no habilitado para la tenancy/región | Cambia a `us-phoenix-1`; si no aparece, prueba `us-chicago-1` o revisa con el administrador |
| `NotAuthorizedOrNotFound` al listar conectores/Vector Store | Falta policy para el usuario o para la VM | Aplica políticas de la sección 1.3 y espera propagación |
| `NamespaceNotFound` al listar buckets | Bucket en otro compartment/región o sin permiso `read buckets` | Verifica compartment/región/namespace y políticas |
| Conector creado pero no indexa archivos | Sin sync manual o falta policy del conector para leer el bucket | Ejecuta **Perform Data Sync**; agrega policy `generativeaivectorconnector` |
| Archivos en estado `failed`/`unsupported` | Formato no soportado (p. ej. DOCX), PDF con contraseña, >100 MB | Convierte a PDF/TXT/MD; reduce tamaño; usa PDF sin contraseña |
| La app responde sin contexto o `num_contexts=0` | Vector Store vacío, sync pendiente, `OCI_VECTOR_STORE_ID` incorrecto o fallback desactivado | Revisa Files y prueba la búsqueda directa de la sección 6 |
| Error 404 en búsqueda del Vector Store | ID incorrecto o endpoint equivocado (usando el endpoint dedicado de chat) | Copia ID y endpoint de **How to use**; el endpoint dedicado `qrobot.pe.inference...` no sirve para Vector Store |
| `metadata.rag_backend` sigue siendo `local` | `.env` no actualizado o proceso no reiniciado | Verifica `.env`, mata y vuelve a lanzar `uvicorn`; revisa logs |
| Fallback silencioso a local | `RAG_FALLBACK_LOCAL=true` | Ponlo en `false` cuando el Vector Store ya funcione |
| Cambios en bucket no aparecen hasta después | Sync manual o programado, no event-driven | Ejecuta **Perform Data Sync** o configura schedule por CLI/SDK |

---

## 10. Costos y buenas prácticas

Precios de referencia de la lista oficial de OCI (EE.UU., verificar en tu tenancy/factura):

- **Vector Store Storage:** ~$0.0042 USD por GB-hora (~$3.07 USD/GB-mes).
- **Vector Store Retrieval:** ~$0.20 USD por 1,000 requests.
- **Object Storage:** se factura aparte (almacenamiento + requests).
- **Embeddings del Vector Store:** el modelo de embeddings es gestionado por el servicio; no usa tu endpoint dedicado de chat. Revisa Usage/Cost si necesitas desglose de embeddings.

Buenas prácticas:

- Mantén los documentos organizados por prefijos (`tramites/`, `manuales/`, `normativa/`).
- Usa nombres claros (`veh-baja.md`) para que el `filename` y el `tramite_id` sean útiles al citar fuentes.
- No subas documentos con datos personales/sensibles sin revisar controles de acceso.
- Mantén el bucket como fuente de verdad; el Vector Store se puede reconstruir volviendo a sincronizar.
- Prueba cambios primero con `scripts/check_rag.py` y luego reinicia el servicio del `8090`.

---

## 11. Checklist final para pasar de local a OCI

- [ ] Policies IAM creadas: Dynamic Group de `qrobotapp01`, `use generative-ai-family` y policy del conector para `object-family`.
- [ ] Bucket `qrobot-rag-tramites` creado en `us-phoenix-1` con prefijo `tramites/`.
- [ ] Documentos generados con `scripts/prepare_oci_rag_documents.py` y subidos al bucket desde consola (o con `--upload`).
- [ ] Vector Store `qrobot-tramites-rag` creado como **Unstructured data** y en estado activo/completado.
- [ ] Data Sync Connector creado apuntando al bucket/prefijo y **Perform Data Sync** ejecutado sin errores.
- [ ] Pestaña **Files** muestra los documentos indexados y `Try semantic search` devuelve fragmentos.
- [ ] Búsqueda directa desde la VM con Instance Principal devuelve HTTP 200 y resultados.
- [ ] `.env` con `RAG_BACKEND=oci_vector_store`, `OCI_VECTOR_STORE_ENABLED=true`, `OCI_VECTOR_STORE_ID=<id>`, `OCI_VECTOR_STORE_ENDPOINT=<endpoint>` y `RAG_FALLBACK_LOCAL=false`.
- [ ] `uvicorn` reiniciado en el `8090` y `POST /chat` responde con `metadata.rag_backend=oci_vector_store` y `num_contexts > 0`.
- [ ] Equipo sabe que los nuevos documentos se suben al bucket y requieren **Perform Data Sync** (manual o programado).

---

## 12. Referencias oficiales de OCI

- Vector Stores (overview): https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-stores.htm
- Crear Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/create-vector-store.htm
- Uso y API del Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/use-vector-store.htm
- Vector Stores API: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-stores-api.htm
- Files API: https://docs.oracle.com/en-us/iaas/Content/generative-ai/files.htm
- Vector Store Files: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-files.htm
- File Batches: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-file-batches.htm
- Data Sync Connectors: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-connectors.htm
- Sincronizar datos al Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/sync-data-vector-store.htm
- Metadata en Object Storage: https://docs.oracle.com/en-us/iaas/Content/generative-ai/add-metadata-object-storage.htm
- Permisos Vector Store: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-permissions.htm
- Permisos conector: https://docs.oracle.com/en-us/iaas/Content/generative-ai/vector-store-connector-permissions.htm
- Autenticación Instance Principal / GenAI: https://docs.oracle.com/en-us/iaas/Content/generative-ai/oci-genai-auth.htm
- Regiones: https://docs.oracle.com/en-us/iaas/Content/generative-ai/agentic-regions.htm
- Formatos/límites RAG desde Object Storage: https://docs.oracle.com/en-us/iaas/Content/generative-ai-agents/RAG-tool-object-storage-guidelines.htm
- CLI vector-store-connector: https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/generative-ai/vector-store-connector.html
- CLI vector-store-connector-file-sync: https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/generative-ai/vector-store-connector-file-sync.html
- Precios: https://www.oracle.com/cloud/price-list/
