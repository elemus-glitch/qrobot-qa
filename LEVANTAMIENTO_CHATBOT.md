# Chatbot QRO — Estructura del proyecto y levantamiento operativo

> **Servidor:** `qrobotapp01` (`10.0.35.195`)
> **Última verificación:** 2026-12-14
> **Estado:** operativo — API del chatbot escuchando en `0.0.0.0:8090`

---

## 1. Resumen del estado actual

| Componente | Tipo | Puerto host | Estado |
|---|---|---|---|
| `gliner2_service` | Contenedor Docker (`gliner2_service-gliner2`) | `8300` | Up (healthy) |
| `asistente_postgres` | Contenedor Docker (`postgres:16-alpine`) | `5434 -> 5432` | Up (healthy) |
| `asistente_pgbouncer` | Contenedor Docker (`edoburu/pgbouncer`) | `6432 -> 5432` | Up (healthy) |
| API chatbot (`api.main:app`) | Proceso Python/Conda (`uvicorn`) | `8090` | Up, `healthy` |

- **URL local:** `http://localhost:8090`
- **URL desde la red:** `http://10.0.35.195:8090` (puerto `8090/tcp` abierto en `firewalld`)
- **Swagger:** `http://localhost:8090/docs`
- **Logs Python:** `/home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.log`

> El puerto `8090` lo expone el **proceso Python (FastAPI/uvicorn)**, no un contenedor.
> Los contenedores Docker son PostgreSQL/PgBouncer (`5434`/`6432`) y GLiNER2 (`8300`).

---

## 2. Estructura del proyecto

Raíz de trabajo: `/home/opc/qrobot-qa/produccion`

```text
/home/opc/qrobot-qa/produccion/
├── models/
│   └── gliner2-large-v1/              # Modelo GLiNER2 (~1.95 GB) montado en el contenedor
├── microservicios/
│   ├── gliner2_service/               # Servicio Docker de extracción/clasificación GLiNER2
│   │   ├── docker-compose.yml
│   │   ├── Dockerfile
│   │   ├── server.py
│   │   └── requirements.txt
│   └── postgres/                      # Proyecto Docker PostgreSQL + PgBouncer
│       ├── docker-compose.yml
│       ├── .env
│       └── init.sql                   # Esquema inicial (tablas user_context, sessions, queries, api_calls)
└── migracion_langgraph/               # Código Python del chatbot (API REST + grafo LangGraph)
    ├── api/
    │   ├── main.py                    # App FastAPI, lifespan y routers
    │   ├── models.py                  # Modelos Pydantic
    │   └── endpoints/
    │       ├── chat.py                # POST /chat, POST /chat/stream
    │       ├── health.py              # GET /health
    │       └── botmaker.py            # Webhooks Botmaker
    ├── config/
    │   └── settings.py                # Configuración centralizada (.env + defaults)
    ├── nodes/
    │   ├── session_loader_node.py
    │   ├── router_node.py             # Clasificación trivial/tramite/consulta_api
    │   ├── handlers_node.py           # Respuestas rápidas
    │   ├── qdrant_context_retrieval_node.py
    │   ├── api_query_node.py
    │   ├── context_builder_node.py
    │   └── generator_node.py          # LLM vía OCI Generative AI (Phoenix)
    ├── state/
    │   └── schema.py                  # PipelineState (TypedDict)
    ├── logs/
    │   ├── langgraph.log
    │   └── uvicorn.log
    ├── langgraph_core.py              # Construcción/compilación del grafo y run_pipeline()
    ├── requirements.txt
    ├── .env
    ├── .env.example
    └── DEPLOYMENT_GUIDE.md
```

### Flujo del grafo LangGraph

```text
session_loader
      │
      ▼
unified_analyzer (router)
      ├── trivial ────────► trivial_handler ──────► END
      ├── off_topic ──────► off_topic_handler ────► END
      ├── consulta_api ───► api_query ─────┐
      └── tramite ────────► qdrant_retrieval ┤
                                             ▼
                                      context_builder
                                             ▼
                                         generator (OCI Phoenix)
                                             ▼
                                            END
```

- El estado de conversación se persiste por `user_id` en PostgreSQL usando `AsyncPostgresSaver` (tabla de checkpoints en la BD `asistente_qro`, puerto `5434`).
- La generación de respuestas usa **OCI Generative AI (Phoenix)** con *Instance Principal*; la configuración se lee de `/etc/qrobot/phoenix.json`.
- Si el mensaje es un saludo/trivial responde sin llamar al LLM.

---

## 3. Servicios Docker

Hay **dos proyectos Docker Compose**:

1. `postgres` (`/home/opc/qrobot-qa/produccion/microservicios/postgres`) → contenedores `asistente_postgres` y `asistente_pgbouncer`.
2. `gliner2_service` (`/home/opc/qrobot-qa/produccion/microservicios/gliner2_service`) → contenedor `gliner2_service`.

### 3.1 PostgreSQL + PgBouncer

```bash
cd /home/opc/qrobot-qa/produccion/microservicios/postgres
sudo docker compose up -d
sudo docker compose ps
```

Configuración (`docker-compose.yml` + `.env`):

```ini
POSTGRES_DB=asistente_qro
POSTGRES_USER=uia_dev2
POSTGRES_PASSWORD=qrobot_2026
POSTGRES_PORT=5434
```

- **PostgreSQL directo:** `localhost:5434` (es el puerto que usa la app: `DB_PORT=5434`).
- **PgBouncer:** `localhost:6432`. No usar en la app por incompatibilidad de autenticación (`md5` vs `scram-sha-256` en PostgreSQL 16).
- Volumen persistente: `postgres_postgres_data` (ya contiene el esquema y checkpoints; no borrar salvo reinicio limpio).
- `init.sql` se monta en `/docker-entrypoint-initdb.d/01-init.sql`: **debe ser un archivo regular**, no un directorio. Ese fue el motivo del fallo anterior (`ExitCode 127`, `not a directory`).
- Comandos útiles:

```bash
# Estado y logs
sudo docker ps --filter name=asistente_postgres --filter name=asistente_pgbouncer
sudo docker logs --tail 50 asistente_postgres

# Verificar BD
sudo docker exec asistente_postgres pg_isready -U uia_dev2 -d asistente_qro
sudo docker exec asistente_postgres psql -U uia_dev2 -d asistente_qro -c '\dt'

# Detener / reiniciar
cd /home/opc/qrobot-qa/produccion/microservicios/postgres
sudo docker compose stop
sudo docker compose restart
```

### 3.2 GLiNER2

```bash
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service
# Si ya está corriendo y healthy, NO hace falta reiniciarlo:
sudo docker compose up -d --no-build
# Si se requiere reconstruir la imagen:
sudo docker compose up -d --build
```

- Imagen local: `gliner2_service-gliner2:latest`
- Comando: `uvicorn server:app --host 0.0.0.0 --port 8300 --workers 2`
- Monta `../../models/gliner2-large-v1` en `/app/models/gliner2-large-v1:ro`
- Healthcheck: `GET http://localhost:8300/health`
- Endpoints: `GET /health`, `POST /extract_entities`, `POST /classify`, `POST /extract_combined`
- Consume ~6.5 GB de RAM (CPU, sin GPU).

```bash
# Verificar
curl -sS http://localhost:8300/health
sudo docker logs --tail 50 gliner2_service
```

### 3.3 Resumen de comandos Docker

```bash
# Ver todo
sudo docker ps -a
sudo docker compose ls

# Levantar ambos proyectos
cd /home/opc/qrobot-qa/produccion/microservicios/postgres && sudo docker compose up -d
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service && sudo docker compose up -d
```

---

## 4. Entorno Python del chatbot

El entorno **no** es `/opt/qrobot/venv` (ese es para OCI CLI/SDK). El entorno correcto es el Conda:

- **Nombre:** `asistente-uia`
- **Ruta:** `/opt/qrobot/conda/opc/envs/asistente-uia`
- **Python:** `3.10.22`
- **Intérprete:** `/opt/qrobot/conda/opc/envs/asistente-uia/bin/python`
- **Uvicorn:** `/opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn`

Paquetes principales ya instalados: `fastapi`, `uvicorn`, `langgraph`, `langgraph-checkpoint-postgres`, `psycopg`, `psycopg-pool`, `httpx`, `oci`, `python-dotenv`, `pydantic`, `sse-starlette`, `scikit-learn`, `qdrant-client`, `locust`, entre otros.

### 4.1 Instalación / verificación de dependencias

```bash
# Verificar que no falten dependencias
/opt/qrobot/conda/opc/envs/asistente-uia/bin/pip check

# Reinstalar requerimientos si fuera necesario
/opt/qrobot/conda/opc/envs/asistente-uia/bin/pip install \
  -r /home/opc/qrobot-qa/produccion/migracion_langgraph/requirements.txt
```

Alternativa con Conda:

```bash
conda activate asistente-uia
```

### 4.2 Variables de entorno (`.env`)

Archivo: `/home/opc/qrobot-qa/produccion/migracion_langgraph/.env`

Valores críticos:

```ini
DB_HOST=localhost
DB_PORT=5434
DB_NAME=asistente_qro
DB_USER=uia_dev2
DB_PASS=qrobot_2026

GLINER2_URL=http://localhost:8300
QDRANT_URL=http://localhost:6333

# OCI Generative AI (Phoenix)
OCI_PHOENIX_CONFIG_PATH=/etc/qrobot/phoenix.json
OCI_MAX_TOKENS=500
OCI_TEMPERATURE=0.2
```

Notas:
- `DB_PASS` debe ser `qrobot_2026` (coincidir con PostgreSQL). El `.env.example` trae `changeme`; si se copia tal cual, falla el checkpointer.
- La configuración real de OCI está en `/etc/qrobot/phoenix.json` (region `us-phoenix-1`, endpoint dedicado y compartment ID). No requiere API keys: usa Instance Principal de la instancia.
- `APPQRO_*`, `BOTMAKER_TOKEN` y `WEBHOOK_TOKEN` tienen placeholders; solo son necesarios si se activan esas integraciones.

### 4.3 Arrancar la API en el puerto 8090

**Siempre ejecutar desde la raíz del proyecto** (los imports y el log relativo `logs/langgraph.log` dependen del directorio actual):

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
mkdir -p logs

# Primer plano
/opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090

# Segundo plano (como está actualmente)
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid
```

Alternativas:

```bash
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
/opt/qrobot/conda/opc/envs/asistente-uia/bin/python api/main.py
# o con conda activado:
conda activate asistente-uia && uvicorn api.main:app --host 0.0.0.0 --port 8090
```

Operación diaria:

```bash
# Ver proceso / logs
pgrep -af 'uvicorn api.main:app'
tail -f /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.log

# Detener
kill $(cat /home/opc/qrobot-qa/produccion/migracion_langgraph/logs/uvicorn.pid)

# Reiniciar
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
kill $(cat logs/uvicorn.pid) 2>/dev/null || true
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid
```

### 4.4 Firewall

`firewalld` está activo y el puerto `8090/tcp` ya está abierto de forma permanente:

```bash
sudo firewall-cmd --list-ports                 # -> 8090/tcp
sudo firewall-cmd --permanent --add-port=8090/tcp
sudo firewall-cmd --reload
```

Si no se requiere acceso externo, basta con consumir la API desde `localhost:8090`.

---

## 5. Cómo hablarle al chatbot desde el puerto 8090

### 5.1 Health check

```bash
curl -sS http://localhost:8090/health
```

Respuesta esperada:

```json
{"status":"healthy","graph_compiled":true,"checkpointer_type":"AsyncPostgresSaver","version":"1.0.0-FASE1"}
```

### 5.2 Chat síncrono

```bash
curl -sS -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_oci","query":"hola"}'
```

Respuesta de ejemplo:

```json
{
  "user_id": "test_oci",
  "response": "¡Hola! Soy el asistente virtual de trámites vehiculares de Querétaro...",
  "tokens": 0,
  "error": null,
  "metadata": {"scenario": "trivial", "intent": "trivial", "num_contexts": 0}
}
```

Consulta que usa el LLM (OCI Phoenix):

```bash
curl -sS -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_oci","query":"cuanto cuesta la tenencia vehicular en Queretaro"}'
```

Respuesta de ejemplo:

```json
{
  "user_id": "test_oci",
  "response": "La tenencia vehicular en Querétaro no tiene un costo fijo...",
  "tokens": 93,
  "error": null,
  "metadata": {"scenario": "sin_contexto_vectorial", "intent": "tramite", "num_contexts": 0}
}
```

> La ruta `/chat/` con slash final también funciona (se registra como alias).

### 5.3 Streaming SSE

```bash
curl -N -X POST http://localhost:8090/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_oci","query":"hola"}'
```

### 5.4 Webhook síncrono Botmaker

```bash
curl -sS -X POST http://localhost:8090/webhook/botmaker/sync \
  -H "Content-Type: application/json" \
  -H "auth-bm-token: F8C4ED44347A4CCA02549B65B25DE6C52F08DBEB" \
  -d '{"user_id":"test_oci","query":"hola"}'
```

### 5.5 Desde otra máquina / navegador

```bash
curl -sS http://10.0.35.195:8090/health
# Documentación interactiva en navegador:
# http://10.0.35.195:8090/docs
```

---

## 6. Procedimiento completo de arranque (orden recomendado)

```bash
# 1) Servicios Docker (proyectos postgres y gliner2_service)
cd /home/opc/qrobot-qa/produccion/microservicios/postgres
sudo docker compose up -d
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service
sudo docker compose up -d --no-build

# 2) Verificar contenedores y GLiNER2
sudo docker ps
curl -sS http://localhost:8300/health

# 3) Verificar PostgreSQL
sudo docker exec asistente_postgres pg_isready -U uia_dev2 -d asistente_qro

# 4) Arrancar API Python en 8090
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
mkdir -p logs
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 &
echo $! > logs/uvicorn.pid
sleep 3

# 5) Validar
curl -sS http://localhost:8090/health
curl -sS -X POST http://localhost:8090/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id":"test_oci","query":"hola"}'
```

---

## 7. Problemas conocidos y notas de recuperación

1. **Código fuente ausente al iniciar la revisión:** el directorio `migracion_langgraph/` no existía en disco (solo quedaban restos en el historial del IDE y en el transcript de una sesión anterior). Se restauraron los archivos recuperables (`api/main.py`, `api/endpoints/health.py`, `config/settings.py`, `nodes/generator_node.py`, `langgraph_core.py`, `requirements.txt`, `.env`, `.env.example`, `DEPLOYMENT_GUIDE.md`) y se reconstruyeron las piezas faltantes necesarias para operar (`api/models.py`, `api/endpoints/chat.py`, `api/endpoints/botmaker.py`, `state/schema.py` y nodos restantes). Conviene respaldar el proyecto y versionarlo en Git.
2. **`init.sql` era un directorio vacío** en `microservicios/postgres/init.sql`, lo que impedía arrancar `asistente_postgres` (`ExitCode 127`). Se restauró como archivo SQL regular desde el transcript; la BD existente ya tenía el esquema, así que no se perdió información.
3. **Compose/Dockerfile faltantes:** se restauraron `docker-compose.yml`, `.env`, `Dockerfile`, `server.py` y `requirements.txt` de los microservicios desde el historial del IDE y del propio contenedor GLiNER2.
4. **PgBouncer:** no utilizarlo para la app; usar PostgreSQL directo en `5434`. PgBouncer sigue corriendo en `6432` por compatibilidad.
5. **Qdrant y datos de trámites:** no hay contenedor Qdrant ni existe `/data/ai-projects/uia_dev/migracion/data/tramites`. El nodo `qdrant_context_retrieval_node` degrada a contexto vacío y el LLM responde con conocimiento general; para RAG documental completo hay que levantar Qdrant y cargar/indexar los trámites.
6. **Integración AppQro/Botmaker:** `api_query_node` y `botmaker.py` son una base funcional mínima; requieren credenciales reales y lógica completa para consultas a APIs gubernamentales y envío de mensajes por Botmaker.
7. **Arranque automático:** el servicio Python no tiene unidad `systemd`; actualmente corre vía `nohup`. Si se quiere persistencia tras reinicio, crear una unidad `systemd` para `uvicorn api.main:app` con `WorkingDirectory=/home/opc/qrobot-qa/produccion/migracion_langgraph`.
8. **OCI Phoenix:** funciona con Instance Principal y `/etc/qrobot/phoenix.json`. Diagnóstico disponible con `qrobot-phoenix doctor` / `qrobot-phoenix check`.
9. **Recursos:** el servidor no tiene GPU y GLiNER2 ocupa ~6.5 GB de RAM; hay margen suficiente con los 15 GB totales, pero evitar réplicas adicionales del modelo.
