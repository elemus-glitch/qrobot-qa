# Panorama de integración de APIs gubernamentales y propuesta para "Pase de Caja" conversacional

> **Fecha:** 2026-12-18  
> **Alcance:** estado real de `produccion/migracion_langgraph`, comparación con `produccion-original/migracion_langgraph`, análisis de `ejemplosApis/pase_caja_node.py` y propuesta de diseño.  
> **Naturaleza del documento:** panorama técnico + propuesta de integración; la propuesta de pase de caja **ya fue implementada** el 2026-12-18 (ver archivos nuevos `nodes/pase_caja_node.py`, `integrations/pase_caja_client.py`, `utils/pase_caja_extract.py`, tests y `.env`). **Nota de implementación:** la versión final solo solicita placas y `3tc`, confirma antes de generar y no ofrece opción de factura (siempre envía `requiere_factura="N"`). Este documento se conserva como análisis/diseño de referencia.  
> **Seguridad:** ninguna credencial real se reproduce aquí; el script de ejemplo contiene credenciales hardcodeadas que deben rotarse y moverse a variables de entorno/gestor de secretos.

---

## 1. Resumen ejecutivo

### 1.1 ¿Ya existe una plantilla para consumir APIs en `produccion/`?

**Sí.** En `produccion/migracion_langgraph` existe una plantilla bastante avanzada para consumir las APIs de **AppQro2**:

- `nodes/api_query_node.py` incluye `AESEncryptor`, `AppQroAPIClient` y el nodo `api_query_node`.
- `nodes/__init__.py`, `langgraph_core.py` y `state/schema.py` ya declaran/instancian el nodo `api_query` y sus campos de estado (`api_query_type`, `api_results`, `api_error`, `api_latency_ms`).
- `nodes/context_builder_node.py` ya tiene `_build_api_section` para insertar datos de API en el prompt.
- `config/settings.py` y `.env.example` ya tienen variables `APPQRO_*`.
- `api/endpoints/botmaker.py` existe (aunque en producción está reducido a una versión mínima).

**Pero la ruta está deshabilitada de facto en producción:**

1. En `router_node.get_unified_schema()` la etiqueta `consulta_api` está comentada.
2. `route_after_unified_analyzer()` redirige explícitamente `consulta_api -> tramite`.
3. `unified_analyzer_node` nunca asigna `api_query_type`; `run_pipeline()` lo resetea a `None`.
4. En el `.env` actual `APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV` son placeholders no válidos (las claves AES ni siquiera son hexadecimales de 32 caracteres), por lo que `AESEncryptor` fallaría al instanciarse.
5. `context_builder._build_api_section` espera una estructura (`adeudos`, `multas`, `verificacion`) que no coincide del todo con lo que devuelve `api_query_node`.
6. `api_query_node` usa `requests` síncrono dentro de `async def` y hace llamadas secuenciales; puede bloquear FastAPI y ser lento.

> Además, **no existe ningún documento sobre "pase de caja" en los 18 JSON de `produccion/tramites/` ni en `produccion/oci_rag_documents/`** (búsqueda sin resultados). Si se quiere que el chatbot responda preguntas informativas sobre el pase de caja desde el RAG, habrá que agregar/actualizar contenido en la base de conocimiento OCI además de implementar la acción de generación.

### 1.2 ¿La plantilla se quedó en `produccion-original/`?

**No, no se quedó solo ahí.** El nodo de APIs AppQro está presente en ambos árboles. Lo que sí está más completo en `produccion-original/` es la integración con **Botmaker** (envío de mensajes, payload nativo, auth Bearer, etc.), que en `produccion/` quedó reducida a webhooks mínimos. La copia `produccion-original/` es histórica y **no debe ejecutarse ni editarse como si fuera producción**.

### 1.3 Hallazgo sobre `pase_caja_node.py`

El script de ejemplo implementa un flujo distinto al de `api_query_node.py` actual:

- **AppQro2 existente:** cifrado AES-CBC campo a campo en headers/body, 8 endpoints individuales + 3 orquestadores (vehículos, adeudos, recibos, fotomultas, etc.).
- **Pase de caja (`pase_caja_node.py`):** API distinta (`appqrovhi-dev.../vehicular/api/v1/...`), autenticación **JWT/Bearer** (`POST /auth/login`), y luego `POST /generarPase` con `{placas, 3tc, requiere_factura, id_usuario}` para obtener una URL de pago.

Por lo tanto, **no conviene forzar el pase de caja dentro de `api_query_node.py`** tal como está; es más limpio crear un cliente/nodo dedicado (`pase_caja`) y conectar un nuevo intent/ruta en el grafo, reutilizando la infraestructura de estado, handlers y observabilidad existente.

### 1.4 Propuesta en una frase

Detectar la intención "pase de caja / liga de pago" desde el router (por regla determinista y opcionalmente GLiNER2), extraer `placas` y `3tc` del lenguaje natural, pedir los datos faltantes en turnos siguientes (estado pendiente persistido), llamar a la API desde un nodo dedicado en un hilo (`asyncio.to_thread`), y responder de forma **determinista** con la URL exacta (sin pasar la URL por el LLM), con flag de activación, credenciales en entorno y pruebas con mocks.

---

## 2. Inventario actual de integraciones API

### 2.1 Comparativa rápida `produccion` vs `produccion-original`

| Aspecto | `produccion/migracion_langgraph` (activo) | `produccion-original/migracion_langgraph` (histórico) |
|---|---|---|
| `nodes/api_query_node.py` (AppQro2 AES) | Presente, completo (8 endpoints + 3 orquestadores) | Presente; **contenido idéntico** (solo difieren finales de línea CRLF) |
| `state/schema.py` (campos API) | Presente | **Contenido idéntico** |
| Nodo `api_query` en grafo LangGraph | Declarado, con arista `api_query -> context_builder` | Declarado igual |
| Ruta `consulta_api` en router | **Deshabilitada** (label comentado y redirect a `tramite`) | También redirigida a `tramite` (con TODO) |
| `context_builder._build_api_section` | Presente, pero desalineado con salida real | Igual de limitado |
| Campos de estado API (`api_query_type`, `api_results`, `api_error`, `api_latency_ms`) | Presentes | Presentes |
| Botmaker | Webhooks mínimos; no envía respuesta a Botmaker; `/sync` permite omitir token; `/action` stub | **Implementación más completa**: `BotmakerClient`, payload nativo, envío `send-messages`, `trigger-intent`, auth `auth-bm-token` y Bearer, attachments, `session_id` |
| Voice endpoint | No existe en producción | `api/endpoints/voice.py` |
| Scripts de indexación/Qdrant y cliente CLI | No están (excepto scripts OCI actuales) | `scripts/index_*`, `cliente_asistente.py`, `locustfile.py` |
| RAG activo | OCI Vector Store | Qdrant/local histórico |
| `settings.py` / `.env` | Variables `APPQRO_*`; valores placeholder/heredados | Variables equivalentes |

Conclusión: la base de API AppQro existe en producción, pero el trabajo pendiente es **activar el flujo, corregir configuración/estructuras y decidir cómo integrar nuevas APIs**; Botmaker completo es la principal pieza que quedó en `produccion-original`.

### 2.2 APIs/integraciones identificadas en el código

| Integración | Archivo(s) | Tipo de auth / protocolo | Estado actual |
|---|---|---|---|
| **AppQro2 (vehículos, adeudos, recibos, fotomultas, póliza, etc.)** | `nodes/api_query_node.py`, `config/settings.py`, `state/schema.py`, `nodes/context_builder_node.py`, `nodes/router_node.py` | AES-CBC 128 + PKCS7, doble Base64; headers `User`/`Password` cifrados; campos body `dataa/datab/...` cifrados | Implementada pero **deshabilitada en ruteo** y con credenciales inválidas/placeholder |
| **Pase de caja (nuevo)** | `ejemplosApis/pase_caja_node.py` (solo ejemplo, fuera de producción) | Login JSON usuario/password → Bearer token; `POST generarPase` JSON | **No integrada** todavía |
| **Botmaker (webhooks)** | `api/endpoints/botmaker.py` | Header `auth-bm-token` contra `BM_WEBHOOK_TOKEN` | Webhooks básicos; sin envío saliente a Botmaker en producción |
| **OCI Generative AI (LLM + RAG)** | `nodes/generator_node.py`, `nodes/retrieval_oci_vector_store.py` | Instance Principal OCI / firma OCI | Activo y funcionando |
| **GLiNER2** | `nodes/router_node.py` → `microservicios/gliner2_service` | HTTP interno sin auth | Activo en `:8300` |
| **PostgreSQL** | `langgraph_core.py`, `docs` | Password DB | Activo en `:5434` (checkpoints) |

Integraciones legacy/no activas: Qdrant, Jina Embeddings, vLLM Mistral, Canary STT (solo referencias en settings/`.env` y `produccion-original/`).

---

## 3. Cómo está implementada hoy la plantilla de APIs AppQro2

### 3.1 `AESEncryptor`

En `produccion/migracion_langgraph/nodes/api_query_node.py`:

- Usa `APPQRO_AES_KEY` y `APPQRO_AES_IV` (hex) con `bytes.fromhex(...)`; AES-CBC 128 bits y padding PKCS7.
- Flujo de cifrado: texto → UTF-8 → Base64 → padding PKCS7 → AES-CBC → Base64.
- Descifrado inverso; `_desencriptar_dict` descifra y parsea JSON.
- Los headers `User` y `Password` se cifran; los campos del body (`dataa`, `datab`, etc.) se cifran individualmente.

> Implicación: el `.env` actual tiene placeholders en key/IV, así que cualquier intento de instanciar `AppQroAPIClient` fallará con `ValueError` en `bytes.fromhex`. Para activar AppQro2 hay que colocar claves hexadecimales válidas o dejar la integración apagada.

### 3.2 `AppQroAPIClient`

- `base_url`: `settings.APPQRO_BASE_URL` (default `https://appqro2.queretaro.gob.mx/index.php/external`).
- `timeout`: `settings.APPQRO_TIMEOUT` (default 30 s).
- Todos los métodos son `POST` JSON con headers cifrados.

Métodos individuales:

| Método Python | Ruta | Datos que envía | Resultado esperado |
|---|---|---|---|
| `obtener_info_usuario(email, telefono)` | `/citizen-info` | `dataa=enc(email)`, `datab=enc(telefono)` | Info de ciudadano (no usado por orquestadores) |
| `obtener_vehiculos(user_id)` | `/vehicles` | `dataa=enc(user_id)` | Lista de vehículos del usuario |
| `obtener_info_vehiculo(user_id, placa)` | `/info-vehicle` | `dataa`, `datab` | Detalle de vehículo |
| `obtener_adeudo(user_id, placa)` | `/get-adeudo-tenencia` | `dataa`, `datab` | Adeudo tenencia/refrendo normalizado |
| `obtener_adeudos_verificacion(user_id, placa)` | `/get-adeudo/verifications` | `dataa`, `datab` | Adeudo/estatus verificación |
| `obtener_poliza_seguro(user_id, placa)` | `/get-policy/vehicle` | `dataa`, `datab` | Póliza/nombre/número/URL |
| `obtener_recibos_pago(user_id, placa)` | `/get-receipts/vehicle` | `dataa`, `datab` | Lista de recibos |
| `obtener_fotomultas(user_id, placa)` | `/get-fotomultas` | `dataa`, `datab` | Fotomultas por placa |

Orquestadores:

- `obtener_info_completa(user_id, placas_filtro=None)`: vehículos + adeudos de tenencia + verificación por cada placa. Devuelve `{success, error, vehiculos, adeudos, adeudos_detalle}`.
- `obtener_recibos_ordenados(user_id, compact=True)`: recibe vehículos, consulta recibos por placa, clasifica (`refrendo`/`tenencia`/`otro`), ordena y devuelve `{ok, recibos}` o `{success, recibos_por_placa}`.
- `obtener_fotomultas_usuario(user_id=None, placas=None, modo="auto", compact=True)`: obtiene placas y consulta fotomultas; devuelve `{ok, fotomultas}` o `{ok, por_placa}`.

> Nota: el docstring habla de "13 endpoints individuales", pero en el código actual hay **8 métodos** individuales y 3 orquestadores. La documentación del archivo está desactualizada en ese conteo.

### 3.3 Nodo `api_query_node`

- Entradas del estado: `user_id` (se usa tal cual como ID de usuario AppQro) y `api_query_type` (default `"info_completa"`).
- Tipos implementados: `info_completa`, `recibos`, `fotomultas`, `vehiculos`.
- `"adeudo_placa"` aparece en el `Literal` de `state/schema.py`, pero **no está implementado** en el nodo.
- `state["placas_filtro"]` existe, pero el nodo no lo usa (siempre llama con `placas_filtro=None`).
- Salidas: `api_results` (dict o None), `api_error` (str o None), `api_latency_ms` (int).
- Si falta `user_id`: devuelve error controlado.
- **Problemas técnicos:**
  - `client = AppQroAPIClient()` se instancia **fuera del `try`**; un fallo de configuración AES no se convierte en `api_error`.
  - Usa `requests` síncrono dentro de `async def`: bloquea el event loop de FastAPI durante las llamadas.
  - Cadenas secuenciales de `1 + 2N` llamadas con timeout 30 s cada una; sin reintentos, sin circuit breaker, sin límite de vehículos.
  - No llama `raise_for_status()`; errores HTTP con cuerpo JSON podrían pasar como datos.
  - Varios `try/except` amplios silencian errores de descifrado/parseo.
  - Los orquestadores pueden devolver `{"success": False, "error": ...}` o `{"ok": False, "error": ...}`, pero `api_query_node` no traslada ese error interno a `api_error`; puede devolver `api_error=None` con un resultado que contiene el error.
  - Bug lógico detectado en `obtener_info_completa`: `_to_bool(sem)` interpreta el semestre `"1"` como `True` (`vigente=true`) en vez de semestre 1; revisar antes de usar verificación en producción.
  - No hay flujo para mapear teléfono/email/contacto a `user_id` AppQro.

### 3.4 Estado, grafo y ruteo (por qué está deshabilitado)

Campos ya existentes en `state/schema.py`:

- `api_query_type`: literal `info_completa | recibos | fotomultas | adeudo_placa | vehiculos`.
- `placas_filtro`, `api_results`, `api_error`, `api_latency_ms`.

En `langgraph_core.py`:

- El nodo `api_query` está agregado al grafo y hay arista condicional `consulta_api -> api_query` y arista `api_query -> context_builder -> generator`.
- `run_pipeline()` resetea `api_results=None`, `api_error=None`, `api_latency_ms=0`, `api_query_type=None` en cada invocación.

Pero en `router_node.py`:

- `get_unified_schema()` solo clasifica `tramite`, `saludo`, `off_topic`; `consulta_api` está comentado.
- `unified_analyzer_node()` no produce `api_query_type`.
- `route_after_unified_analyzer()`:
  ```python
  if intent == "consulta_api":
      logger.info("[ROUTER] consulta_api redirigido a tramite (API deshabilitada temporalmente)")
      return "tramite"
  ```
- Resultado: hoy ninguna consulta normal llega a `api_query_node`.

### 3.5 `context_builder` y forma de los resultados

- `_build_api_section(api_results)` solo entiende:
  - `adeudos`: dict por placa o directo con `total`, `status`, `pending`.
  - `multas`: `{"items": [...], "total": ...}`.
  - `verificacion`: `{"estatus": ..., "ultima_fecha": ...}`.
- Devuelve sección `api_data` titulada `DATOS ACTUALIZADOS`, que se coloca antes del contexto RAG en el prompt.
- **Desalineación real:**
  - `info_completa` devuelve `vehiculos` y `adeudos_detalle` (tenencia/verificación), pero no `multas` ni `verificacion` como espera `_build_api_section`.
  - `recibos` devuelve `recibos`; `fotomultas` devuelve `fotomultas`; la sección no los renderiza.
  - `api_error` solo se loguea como warning, no se incluye en el prompt.
- Conclusión: para activar AppQro2 hay que alinear `_build_api_section` (o transformar la salida antes de pasarla) y decidir qué datos van al LLM y cuáles se responden de forma determinista.

### 3.6 Variables de entorno actuales de APIs

En `config/settings.py` y `.env.example`:

- `APPQRO_BASE_URL`, `APPQRO_USER`, `APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV`, `APPQRO_TIMEOUT`.
- `BOTMAKER_TOKEN`, `BOTMAKER_API_URL`, `WHATSAPP_CHANNEL`, `BM_WEBHOOK_TOKEN`, `WEBHOOK_TOKEN`.

Estado en el `.env` real del servidor (sin exponer valores):

- `APPQRO_PASSWORD`, `APPQRO_AES_KEY`, `APPQRO_AES_IV`, `BOTMAKER_TOKEN`, `WEBHOOK_TOKEN`: **placeholders** (`CAMBIAR_ESTE_VALOR` o similares).
- `BM_WEBHOOK_TOKEN`: tiene valor real configurado.
- `APPQRO_BASE_URL`: apunta al endpoint de AppQro2 (`index.php/external`).

> `settings.py` tiene además valores por defecto hardcodeados de credenciales/tokens que parecen reales/heredados (password AppQro, AES key/IV, `BM_WEBHOOK_TOKEN`). Deben rotarse y eliminarse del código; no deben usarse como fallback en producción.

---

## 4. Análisis de `ejemplosApis/pase_caja_node.py`

### 4.1 Qué hace

El script define un cliente `PaseCajaClient` y un nodo `pase_caja_node`:

```text
Usuario/chat
   │
   ▼
pase_caja_node(state: {placas, "3tc"})
   │
   ├─ valida que existan placas y 3tc
   │
   ▼
PaseCajaClient.generar_pase(placas, tres_tc)
   │
   ├─ 1) POST {APPQRO_PASE_TOKEN_URL}  JSON {username, password}
   │      → si codigo == 1 y datos.token: obtiene Bearer token
   │
   └─ 2) POST {APPQRO_GENERAR_PASE_URL}  JSON {
   │           "placas": PLACAS_MAYUSCULAS,
   │           "3tc": "099",
   │           "requiere_factura": "N",
   │           "id_usuario": "STI-CHAT-BOT-WS"
   │        }  header Authorization: Bearer <token>
   │      → si codigo == 1 y datos.url: devuelve la URL de pago
   │
   ▼
state: api_results = URL (str) | api_error = mensaje | api_latency_ms
```

Variables de entorno que ya contempla el script (con defaults):

| Variable | Uso | Default observado (no secreto) |
|---|---|---|
| `APPQRO_PASE_TOKEN_URL` | Login para obtener token | `https://appqrovhi-dev.queretaro.gob.mx/vehicular/api/v1/appqro/auth/login` |
| `APPQRO_GENERAR_PASE_URL` | Generar pase | `https://appqrovhi-dev.queretaro.gob.mx/vehicular/api/v1/appqro/generarPase` |
| `APPQRO_PASE_USER` | Usuario login | credencial hardcodeada en el ejemplo (mover a `.env` y rotar) |
| `APPQRO_PASE_PASS` | Password login | credencial hardcodeada en el ejemplo (mover a `.env` y rotar) |
| `APPQRO_REQUIERE_FACTURA` | `"N"`/`"S"` por defecto | `"N"` |
| `APPQRO_ID_USUARIO` | Identificador de consumidor | `"STI-CHAT-BOT-WS"` |
| `APPQRO_TIMEOUT` | Timeout HTTP | `15` s |

> El default apunta a un ambiente **`-dev`**. Antes de habilitar en producción hay que confirmar con el equipo de gobierno las URLs, credenciales y si el pase generado en dev es válido para pruebas. **No reutilizar las credenciales hardcodeadas del script en código versionado.**

### 4.2 Contrato observado (a confirmar con la API real)

Login request:
```json
{"username": "...", "password": "..."}
```
Respuesta esperada:
```json
{"codigo": 1, "datos": {"token": "<jwt/bearer>"}}
```
Error: `{"codigo": -1, "mensaje": "..."}` (o estructura equivalente; el script usa `data.get("mensaje")`).

Generar pase request:
```json
{
  "placas": "ULM738G",
  "3tc": "099",
  "requiere_factura": "N",
  "id_usuario": "STI-CHAT-BOT-WS"
}
```
Respuesta esperada:
```json
{"codigo": 1, "datos": {"url": "https://..."}}
```
Error: `{"codigo": -1, "mensaje": "..."}`.

Observaciones:
- `"3tc"` no es un identificador Python válido si se usara como variable, pero como clave de diccionario/JSON es válido; en el estado del chatbot conviene llamarlo `tres_tc` o `tarjeta_3tc` y mapearlo a `"3tc"` solo al construir el payload HTTP.
- Significa **últimos 3 dígitos de la tarjeta de circulación** (el script pide `tres_tc` y lo documenta como `3tc`).
- El script hace login + generar en cada llamada; se podría cachear el token si la API lo permite (verificando expiración), pero no es obligatorio en la primera versión.
- `requiere_factura` es opcional en la práctica (default `"N"`); si el usuario pide factura habría que enviar `"S"` o preguntar.

### 4.3 Riesgos y detalles técnicos del script

1. **Credenciales hardcodeadas** en el archivo (`APPQRO_PASE_USER`/`PASS` defaults). Deben rotarse y vivir solo en `.env`/gestor de secretos; no copiarse a Git ni a este documento.
2. **Bloqueo del event loop:** `pase_caja_node` es `async def` pero llama a `PaseCajaClient.generar_pase()` con `requests` síncrono. En FastAPI debe ejecutarse con `asyncio.to_thread(...)` o migrar a `httpx.AsyncClient`.
3. **Defaults evaluados al importar:** los valores de `os.getenv(...)` se evaluaron al cargar el módulo; si se integra al chatbot, conviene leer desde `settings.py` (que hace `load_dotenv()` al importar) o resolver en tiempo de ejecución.
4. **Sin `raise_for_status()`:** un HTTP 4xx/5xx con cuerpo JSON se interpreta por `codigo/mensaje`; si el cuerpo no es JSON, el `except` devuelve mensaje genérico. Conviene registrar status/request-id (sin datos sensibles) y validar.
5. **Sin validación de `placas`/`3tc`:** solo `strip().upper()` para placas y `strip()` para `3tc`; no valida formato ni longitud de 3 dígitos. La validación debe hacerse antes de llamar a la API.
6. **PII y logs:** `3tc` es un dato parcial de tarjeta de circulación; no debe loguearse ni enviarse al LLM. El script no loguea el payload, pero el estado de LangGraph lo persistiría si se guarda sin cuidado.
7. **URL de pago:** el script devuelve la URL sin validar esquema/dominio; validar que sea `https://` y, si es posible, del dominio esperado antes de mostrarla.
8. **`api_results` en el script es `str`, pero `PipelineState` lo tipa como `Optional[dict]`** y `context_builder._build_api_section` espera un dict con claves específicas. Si se conecta directo al flujo actual `api_query -> context_builder -> generator`, la URL no se renderizaría y el LLM no la vería.
9. **No hay soporte multi-turno:** si faltan datos devuelve error y no guarda estado pendiente; el chatbot tendría que volver a pedir placas/3tc.
10. **Sin idempotencia/confirmación:** cada llamada exitosa genera un pase nuevo; definir si se reutiliza/cancela o si se confirma antes de llamar (especialmente si la API tiene efectos o límites).
11. **Choque de `APPQRO_TIMEOUT`:** el script usa `APPQRO_TIMEOUT` con default 15, pero el `.env` activo ya lo tiene en `30` para AppQro2; si se reutiliza esa variable el timeout real será 30. Se recomienda una variable separada (`APPQRO_PASE_TIMEOUT`) para no alterar la integración existente.
12. **Sin `load_dotenv()` en el script:** el ejemplo no importa `settings`; si se ejecuta como script aislado solo toma variables del entorno de la shell (o sus defaults hardcodeados). Al integrarlo al chatbot debe leer la configuración desde `config/settings.py`.

---

## 5. Propuesta para integrar "Pase de Caja" desde conversación natural

### 5.1 Principios de diseño

- **Separar la nueva API de AppQro2:** son endpoints, autenticación y contratos distintos; crear un cliente/nodo dedicado evita romper `api_query_node` y facilita pruebas.
- **No pasar la URL de pago por el LLM:** el enlace debe devolverse tal cual desde un nodo determinista (sin riesgo de que el modelo lo trunque/cambie) y con texto claro para el usuario.
- **Pedir solo lo necesario:** `placas` y `3tc`; `requiere_factura` por defecto `"N"` (o preguntar opcionalmente); nunca pedir la tarjeta completa ni credenciales.
- **Confirmación explícita antes de generar:** mostrar resumen (placas, terminación enmascarada, factura sí/no) y esperar `"sí"`/confirmación clara; permitir cancelar/corregir. Evita pases generados por interpretación errónea o doble clic.
- **No loguear ni exponer `3tc`:** enmascarar placas y `3tc` en logs/mensajes; minimizar su persistencia y no incluirlo en prompts/metadatos/logs; limpiar `3tc` del estado al terminar/cancelar.
- **Multi-turno controlado:** guardar una acción pendiente (`pending_action`/`pase_caja_status`) para completar datos faltantes y confirmar sin que el usuario repita todo; con TTL para expirar flujos abandonados.
- **Idempotencia y límites:** evitar pases duplicados por reintentos/webhooks repetidos; considerar rate limiting/cuota por usuario.
- **Feature flag y entorno:** `PASE_CAJA_ENABLED=false` inicialmente; URLs/credenciales por variables de entorno (sin defaults con credenciales); confirmar endpoint productivo antes de activar.
- **Degradación segura:** si la API falla, responder con mensaje claro y controlado, no inventar ligas ni exponer mensajes internos crudos; registrar error sanitizado.

### 5.2 Flujo conversacional propuesto

```text
Usuario: "Quiero generar mi pase de caja para las placas ULM738G"
   │
   ▼
session_loader (lee estado persistido; ve pending_action si existe)
   │
   ▼
unified_analyzer / router
   ├─ detecta intención pase_caja (regex/keyword y/o GLiNER2)
   ├─ extrae placas = ULM738G; 3tc = ausente
   └─ route_after_unified_analyzer -> "pase_caja"
   │
   ▼
pase_caja_node
   ├─ faltan datos -> response_final = "Para generar tu pase necesito los últimos 3 dígitos..."
   ├─ guarda pending_action="pase_caja", estado "collecting"
   └─ termina en END (sin llamar API ni LLM)
   │
Usuario: "099"
   │
   ▼
session_loader -> unified_analyzer (detecta pending_action y respuesta numérica)
   │
   ▼
pase_caja_node
   ├─ ya tiene placas + 3tc -> valida
   ├─ muestra confirmación: "¿Genero tu pase para placas ULM***, terminación ***099, sin factura? (sí/no)"
   ├─ estado "confirming"
   └─ termina en END
   │
Usuario: "sí"
   │
   ▼
unified_analyzer (detecta pending_action y confirmación) -> pase_caja_node
   ├─ llama API (en hilo) solo con confirmación
   ├─ éxito: response_final = "Listo, generé tu pase de caja para las placas ULM***:\n<URL>\n..."
   ├─ limpia pending_action y 3tc
   └─ termina en END
```

Máquina de estados sugerida: `collecting → confirming → processing → completed / failed / cancelled`. Si el usuario da todo en un solo mensaje ("Genera pase de caja placas ULM738G, 3tc 099"), el flujo pide confirmación y luego genera. Si dice "cancelar" o cambia de tema, se limpia el flujo pendiente y sigue el flujo normal. Si pasan ~10–15 minutos sin completar, expirar el flujo pendiente.

### 5.3 Detección de intención y extracción de datos

#### a) Detección de intención

Recomendación híbrida (determinista primero, GLiNER como apoyo):

- En `router_node` agregar regla/keyword en `enhance_with_keywords` o función `detect_pase_caja_intent(query)` con frases como:
  - `pase de caja`, `generar pase`, `liga de pago`, `link de pago`, `pase para pagar`, `pase de pago`, `referencia de pago` (solo cuando se relacione con trámite vehicular/placas).
- Agregar etiqueta `pase_caja` al schema de clasificación de GLiNER2 (opcional, con descripción clara) **y** una regla de prioridad en `map_entities_to_tramites`/router para que esta intención gane sobre `tramite` cuando aparezca el patrón explícito.
- Agregar en `route_after_unified_analyzer`:
  ```python
  if intent == "pase_caja" or state.get("pending_action") == "pase_caja":
      return "pase_caja"
  ```
  Con cuidado de no interceptar preguntas informativas: "¿qué es un pase de caja?" debería ir a RAG (consulta de trámite), no a generar un pase. Se puede condicionar a verbos de acción (`generar`, `sacar`, `obtener`, `dame`, `necesito`, `quiero`) o a que falte/presente datos; frases puramente de definición se responden con RAG.

#### b) Extracción de `placas`

- Reutilizar la entidad GLiNER `placas_vehiculares` y `post_process_entities` (regex de placas actual, aunque conviene ampliar/validar formatos de Querétaro).
- Ejemplo actual: `ULM738G` coincide con `[A-Z]{3}-?\d{2,3}-?[A-Z0-9]{1,2}`.
- Normalizar a mayúsculas y sin espacios/guiones al momento de usar; guardar forma normalizada.

#### c) Extracción de `3tc`

Agregar al schema GLiNER2 una entidad, por ejemplo:

```python
"tres_tc": "Últimos 3 dígitos de la tarjeta de circulación (3tc)"
```

Y reglas deterministas en `enhance_with_keywords` / extractor previo del nodo:

- Frases explícitas: `3tc 099`, `3 tc: 099`, `últimos 3 dígitos 099`, `terminación 099`, `termina en 099`.
- Si hay `pending_action="pase_caja"` y la consulta completa es solo 3 dígitos (`^\s*\d{3}\s*$`), tomarlo como `3tc` (evitando confundir con años u otros números).
- Validar `^\d{3}$`; si no cumple, pedir de nuevo sin llamar a la API.
- Nunca pedir ni aceptar `3tc` en el prompt del LLM; se maneja en el router/nodo determinista.

#### d) `requiere_factura`

- Default `"N"` desde `settings.APPQRO_REQUIERE_FACTURA`.
- Si el usuario dice "con factura", "requiere factura", "sí factura" → `"S"`; "sin factura" → `"N"`.
- Opcionalmente, si no se menciona, se puede asumir `"N"` (como el script actual) o preguntar; para primera versión se recomienda default `"N"` y documentarlo.

### 5.4 Estado y multi-turno en LangGraph

Agregar a `PipelineState` (`state/schema.py`) un conjunto de campos dedicados, por ejemplo:

```python
# === PASE DE CAJA ===
pase_caja_status: Optional[Literal[
    "collecting", "confirming", "processing",
    "completed", "failed", "cancelled"
]]
pase_caja_placas: Optional[str]
pase_caja_tres_tc: Optional[str]           # dato sensible: nunca loguear; limpiar al terminar/cancelar
pase_caja_requiere_factura: Optional[str]  # "N" | "S"
pase_caja_id_usuario: Optional[str]
pase_caja_missing: Optional[List[str]]     # ["placas"], ["3tc"], []
pase_caja_confirmed: Optional[bool]
pase_caja_url: Optional[str]
pase_caja_error: Optional[str]
pase_caja_request_id: Optional[str]        # trazabilidad/idempotencia
pase_caja_updated_at: Optional[str]        # ISO timestamp para TTL del flujo
pase_caja_last_question: Optional[str]     # "placas" | "3tc" | "confirm"
pending_action: Optional[str]              # alternativa/compatibilidad con otros flujos
```

Recomendaciones de persistencia:
- No guardar la tarjeta completa ni el token Bearer en el estado.
- El checkpointer de PostgreSQL persiste todo el estado por `thread_id=user_id`; por eso `pase_caja_tres_tc` debe limpiarse inmediatamente tras la llamada, cancelación o expiración, y conviene documentar/enmascarar PII en el estado persistido.
- Si el nodo responde directo sin pasar por `generator_node`, agregar manualmente los mensajes `user`/`assistant` a `messages` para no romper el historial conversacional.

Alternativas de diseño:

- **Mínimo cambio:** usar `api_query_type="pase_caja"` y reutilizar `api_results/api_error/api_latency_ms`, pero con una estructura dict (`{"pase_caja": {"url": ..., "placas": ...}}`) o un campo explícito `pase_caja_url`; nunca un string suelto porque `context_builder` y el contrato actual esperan dict.
- **Recomendado:** nodo y campos dedicados + `pending_action` para clarificación. Mantener `api_error`/`api_latency_ms` si se quiere compatibilidad de observabilidad, pero no sobrescribir `api_results` de AppQro2 con tipos incompatibles.

Punto crítico con el checkpointer: `run_pipeline()` resetea muchos campos en `initial_state`. Los campos `pending_action`/`pending_action_data` **no deben incluirse en el reset** (o deben tomarse/actualizarse con lógica explícita), porque el estado pendiente debe sobrevivir entre turnos del mismo `thread_id=user_id`. Al completar, fallar o cancelar, el nodo debe poner `pending_action=None` y limpiar `3tc`/datos temporales. Validar este comportamiento con una prueba de dos invocaciones consecutivas usando el mismo `user_id` (stateless no conserva entre invocaciones; probar con checkpointer o simular estado).

### 5.5 Grafo y nodo propuesto

Opciones:

- **Opción recomendada (dedicada y determinista):**
  - Nuevo nodo `nodes/pase_caja_node.py` con máquina de estados (`collecting`/`confirming`/`processing`/`completed`/`failed`/`cancelled`) y un cliente HTTP separado (recomendado `integrations/pase_caja_client.py` con `httpx.AsyncClient`, errores tipados y timeout configurable; utilidades de extracción en `utils/pase_caja_extract.py`).
  - Agregar nodo `"pase_caja"` en `_build_graph()`.
  - Condicional desde `unified_analyzer` (o desde `session_loader`) con destino `"pase_caja"`.
  - Arista `pase_caja -> END` (el nodo escribe `response_final`, `tokens_generados=0`; no pasa por `generator`).
  - `pase_caja_node` debe encargarse de: (1) unir datos del turno y pendientes; (2) pedir faltantes uno a uno; (3) confirmación explícita; (4) idempotencia (clave hash de usuario/placas/3tc/factura/id_usuario con TTL en memoria/Redis/Postgres); (5) validar URL `https://`; (6) limpiar `3tc`/pendientes al terminar o cancelar.
  - Si se quisiera que el LLM redacte alrededor de la URL, se podría usar `context_builder + generator`, pero **no se recomienda** para la URL por riesgo de alteración; si se hace, inyectar la URL exacta en el contexto y pedir copiarla literalmente, y agregar validación posterior de que la URL aparece intacta.
- **Opción de convergencia con APIs existentes:**
  - Crear un `api_dispatch`/router de acciones que decida entre `api_query` (AppQro2 AES) y `pase_caja` (JWT), ambos terminando en handlers deterministas o en `context_builder`. Útil si se prevén muchas APIs nuevas; más trabajo inicial.

Para el multi-turno se puede:

- Hacer que `unified_analyzer_node` revise primero `state.get("pending_action")`:
  - Si `pending_action == "pase_caja"` y la query es cancelación → limpiar y seguir flujo normal.
  - Si es un dato válido (3tc/placas) o frase corta → devolver `intent="pase_caja"`, datos extraídos y `route_after_unified_analyzer -> "pase_caja"` sin llamar a GLiNER (ahorra ~6 s y evita que "099" se clasifique como otra cosa).
  - Si es una pregunta distinta → limpiar pending y procesar normal.
- Alternativamente, condicional después de `session_loader` si hay pending; pero requiere cambiar la arista fija `session_loader -> unified_analyzer` por condicional. La primera opción reutiliza mejor el grafo actual.

### 5.6 Cliente HTTP propuesto (`PaseCajaClient`)

Adaptar el script de ejemplo:

- Leer configuración desde `config/settings.py` / `.env` (no defaults con credenciales):
  - `APPQRO_PASE_TOKEN_URL`
  - `APPQRO_GENERAR_PASE_URL`
  - `APPQRO_PASE_USER`
  - `APPQRO_PASE_PASS`
  - `APPQRO_REQUIERE_FACTURA` (default `"N"`)
  - `APPQRO_ID_USUARIO` (default `"STI-CHAT-BOT-WS"`)
  - `APPQRO_PASE_TIMEOUT` (o reutilizar `APPQRO_TIMEOUT`, ideal separado)
  - `PASE_CAJA_ENABLED` (feature flag)
- Métodos:
  - `_obtener_token() -> token|error` con validación de respuesta (incluir que `data` sea `dict`, `codigo == 1`, token no vacío) y logging sanitizado (sin usuario/password/token).
  - `generar_pase(placas, tres_tc, requiere_factura, id_usuario) -> (ok, url|error)`.
  - Validar `placas` (regex/formato acordado con la API), `tres_tc` (3 caracteres/dígitos según contrato), `requiere_factura` (`S`/`N`), URL devuelta (`https://` y dominio esperado si se define allowlist).
  - Usar `httpx.AsyncClient` o `requests` en `asyncio.to_thread`; `httpx.Timeout(connect=..., read=..., write=..., pool=...)`; límite de tamaño de respuesta; no reintentar `generarPase` sin control de idempotencia.
  - Opcional: cachear token en memoria con TTL si la API lo permite; si `generarPase` devuelve 401, invalidar y reintentar login una vez.
  - Excepciones tipadas (`PaseCajaConfigError`, `PaseCajaTimeoutError`, `PaseCajaAuthError`, `PaseCajaValidationError`, `PaseCajaError`) para mapear a mensajes de usuario seguros.
- Normalizar en el payload HTTP el campo `"3tc"` (aunque internamente se llame `tres_tc`).
- No registrar `password`, `token`, `3tc`, placas completas (usar `ABC***`/`A***23`) ni URL completa con tokens/query sensible en logs; registrar `correlation_id`, `api_stage`, `http_status`, `api_codigo`, `latency_ms` y request-id si la API lo devuelve.

### 5.7 Respuesta al usuario y metadatos

Respuestas deterministas desde `pase_caja_node`:

- **Confirmación previa (recomendada):**
  ```text
  Voy a generar tu pase de caja con estos datos:
  - Placas: ULM***
  - Terminación de tarjeta de circulación: ***099
  - Factura: No (si necesitas factura, dime "con factura")

  ¿Confirmas? Responde "sí" para generar o "cancelar".
  ```
- **Éxito:**
  ```text
  Listo, generé tu pase de caja para las placas ULM***:

  Puedes pagarlo en este enlace:
  <URL exacta>

  El enlace es personal; no lo compartas.
  ```
- **Faltan placas:** "¿Para qué placas quieres generar el pase de caja? (ejemplo: ULM738G)"
- **Falta 3tc:** "Para generar el pase de caja de las placas ULM***, necesito los últimos 3 dígitos de tu tarjeta de circulación (3tc, no la tarjeta completa)."
- **Formato inválido:** pedir corrección sin llamar a la API.
- **Error de API/autenticación:** mostrar mensaje claro y sanitizado ("No fue posible generar el pase de caja en este momento: <mensaje controlado>. Intenta más tarde o verifica los datos."); no exponer stack/token/credenciales.
- **Feature deshabilitada:** "La generación de pase de caja aún no está disponible." (o redirigir a información del trámite con RAG).

Metadatos recomendados en la respuesta (si se requiere observabilidad):
- `api_latency_ms`, `api_action="pase_caja"`, `pase_caja_url` (opcional; cuidado con logs), `error` controlado; nunca incluir `3tc`.
- En `run_pipeline` metadata actual ya expone `retrieval`; se podría añadir `api` resumido sin PII.

### 5.8 Seguridad, privacidad y cumplimiento

- **Credenciales:** quitar defaults hardcodeados del script; usar variables de entorno/secretos con permisos `600`; rotar las credenciales expuestas del ejemplo; no versionar `.env`.
- **3tc:** dato parcial de tarjeta de circulación; no loguear, no enviar al LLM, no devolverlo en la respuesta, limpiar del estado tras completar/cancelar. Considerar si se puede evitar persistirlo en checkpoints (o limpiar campos tras el turno).
- **Placas:** también son dato personal/vehicular; cuidar logs y acceso a conversaciones.
- **Endpoints:** confirmar URLs productivas y si dev requieren TLS/allowlist; validar que la URL de pago sea `https` y del dominio esperado.
- **Abuso/rate limit:** agregar flag, timeout, límite de intentos por usuario/sesión y idempotencia/confirmación si la API lo requiere.
- **Botmaker:** cuando se envíe el enlace por WhatsApp/web, revisar que el canal lo haga clickeable y no lo acorte/altere; evitar exponer datos en logs de Botmaker.

### 5.9 Variables de entorno nuevas propuestas (`.env.example`)

```ini
# === AppQro Pase de Caja (JWT/Bearer) ===
PASE_CAJA_ENABLED=false
APPQRO_PASE_TOKEN_URL=https://<host>/vehicular/api/v1/appqro/auth/login
APPQRO_GENERAR_PASE_URL=https://<host>/vehicular/api/v1/appqro/generarPase
APPQRO_PASE_USER=<usuario>
APPQRO_PASE_PASS=<password>
APPQRO_REQUIERE_FACTURA=N
APPQRO_ID_USUARIO=STI-CHAT-BOT-WS
APPQRO_PASE_TIMEOUT=15
```

No copiar los valores reales del script de ejemplo a `.env.example` ni a Git; las credenciales actuales del ejemplo deben considerarse comprometidas y rotarse.

---

## 6. Archivos a crear/modificar (propuesta, aún sin implementar)

| Archivo | Acción propuesta |
|---|---|
| `produccion/migracion_langgraph/integrations/pase_caja_client.py` (o `nodes/pase_caja_node.py`) | **Nuevo**: `PaseCajaClient` async con `httpx`, login Bearer, `generarPase`, token cache opcional, errores tipados, config desde settings, validaciones y logging sanitizado. |
| `produccion/migracion_langgraph/nodes/pase_caja_node.py` | **Nuevo**: nodo LangGraph con máquina de estados (`collecting`/`confirming`/`processing`/`completed`/`failed`/`cancelled`), confirmación, idempotencia, limpieza de PII. |
| `produccion/migracion_langgraph/utils/pase_caja_extract.py` | **Nuevo (opcional recomendado)**: regex/keywords de placas, `3tc`, factura, intención, confirmación/cancelación, normalización y enmascaramiento. |
| `produccion/migracion_langgraph/config/settings.py` | Agregar campos `APPQRO_PASE_ENABLED`/`PASE_CAJA_ENABLED`, `APPQRO_PASE_TOKEN_URL`, `APPQRO_GENERAR_PASE_URL`, `APPQRO_PASE_USER`, `APPQRO_PASE_PASS`, `APPQRO_REQUIERE_FACTURA`, `APPQRO_ID_USUARIO`, `APPQRO_PASE_TIMEOUT`, `APPQRO_PASE_CONNECT_TIMEOUT`, TTL de flujo/idempotencia; eliminar/rotar defaults sensibles; validación fail-closed. |
| `produccion/migracion_langgraph/state/schema.py` | Agregar campos `pase_caja_*` (status, placas, 3tc, factura, missing, confirmed, url, error, timestamps) y/o `pending_action`. |
| `produccion/migracion_langgraph/nodes/router_node.py` | Detectar intención `pase_caja` (keywords/regex + posible label GLiNER), extraer `placas`/`tres_tc`/`requiere_factura`, precheck de flujo pendiente antes de GLiNER2, no confundir preguntas informativas con generación. |
| `produccion/migracion_langgraph/nodes/__init__.py` | Exportar `pase_caja_node`. |
| `produccion/migracion_langgraph/langgraph_core.py` | Registrar nodo `pase_caja`; agregar ruta condicional `"pase_caja": "pase_caja"`; arista `pase_caja -> END`; preservar campos pendientes entre turnos; exponer metadata segura (`pase_caja_status`, `pase_caja_url`). |
| `produccion/migracion_langgraph/tests/test_pase_caja_extraction.py`, `test_pase_caja_router.py`, `test_pase_caja_node.py`, `test_pase_caja_e2e.py` | **Nuevos**: extracción, router/precheck multi-turno, cliente/nodo con HTTP mockeado (éxito, errores, timeout, faltantes, confirmación, cancelación, no logs de secretos/PII, idempotencia) y E2E de grafo/API. |
| `produccion/migracion_langgraph/tests/test_rag_local.py` | Opcional: regresión de que consultas normales de trámites no se desvían a `pase_caja`. |
| `produccion/migracion_langgraph/.env.example` | Documentar variables nuevas con placeholders; no credenciales reales. |
| `produccion/migracion_langgraph/.env` | Configurar localmente (ignorado por git) cuando el equipo confirme endpoints/credenciales. |
| `produccion/migracion_langgraph/api/endpoints/botmaker.py` (fase posterior) | Si se quiere enviar el enlace por Botmaker, completar cliente saliente o integrar la referencia de `produccion-original`. |
| `DOCUMENTACION_SISTEMA_CHATBOT.md` / este documento | Actualizar estado cuando se implemente. |

### 6.1 Pseudocódigo del nodo

```python
async def pase_caja_node(state: PipelineState) -> Dict[str, Any]:
    placas = normalize_placas(state.get("pase_caja_placas") or state.get("placas"))
    tres_tc = normalize_3tc(state.get("pase_caja_tres_tc") or state.get("tres_tc"))

    if not settings.PASE_CAJA_ENABLED:
        return {"response_final": "La generación de pase de caja aún no está disponible.", "...": ...}

    if not placas:
        return {
            "response_final": "¿Para qué placas quieres generar el pase de caja? (ejemplo: ULM738G)",
            "pending_action": "pase_caja",
            "pending_action_data": {"placas": None},
            "tokens_generados": 0,
        }

    if not tres_tc:
        return {
            "response_final": f"Para generar el pase de caja de las placas {placas}, necesito los últimos 3 dígitos de tu tarjeta de circulación (3tc).",
            "pending_action": "pase_caja",
            "pending_action_data": {"placas": placas},
            "tokens_generados": 0,
        }

    start = time.time()
    ok, result = await asyncio.to_thread(
        _generar_pase_sync, placas, tres_tc, requiere_factura
    )
    latency_ms = int((time.time() - start) * 1000)

    if ok:
        return {
            "response_final": (
                f"Listo, generé tu pase de caja para las placas {placas}:\n{result}\n\n"
                "Abre la liga para continuar con el pago."
            ),
            "pase_caja_url": result,
            "api_error": None,
            "api_latency_ms": latency_ms,
            "pending_action": None,
            "pending_action_data": None,
            "pase_caja_tres_tc": None,  # limpiar dato sensible
            "tokens_generados": 0,
        }
    return {
        "response_final": f"No fue posible generar el pase de caja: {result}",
        "pase_caja_url": None,
        "api_error": result,
        "api_latency_ms": latency_ms,
        "pending_action": None,
        "pending_action_data": None,
        "pase_caja_tres_tc": None,
        "tokens_generados": 0,
    }
```

### 6.2 Pseudocódigo de detección/extracción en router

```python
PASE_CAJA_RE = re.compile(
    r"\b(pase\s+de\s+caja|generar\s+(?:el\s+)?pase|liga\s+de\s+pago|"
    r"link\s+de\s+pago|pase\s+para\s+pagar|pase\s+de\s+pago)\b",
    re.IGNORECASE,
)
PASE_CAJA_ACTION_RE = re.compile(
    r"\b(generar|sacar|obtener|dame|necesito|quiero|solicitar|crear)\b",
    re.IGNORECASE,
)
PLACA_RE = re.compile(r"\b[A-Z]{3}-?\d{2,3}-?[A-Z0-9]{1,2}\b", re.IGNORECASE)
TRES_TC_RE = re.compile(
    r"(?:3\s*tc|3tc|ultimos?\s+3|ultimos?\s+tres|termina(?:cion)?\s+en?)\D{0,15}(\d{3})\b",
    re.IGNORECASE,
)
```

- Si `PASE_CAJA_RE` + verbo de acción (o `pending_action == "pase_caja"`): intent `pase_caja`.
- Extraer placas de `extracted_entities` o regex.
- Extraer `tres_tc` de regex/entidad o, si hay pending y la query es solo `\d{3}`, tomarla.
- Si la consulta es informativa ("¿qué es un pase de caja?", "¿dónde pago?") sin verbo de acción: no activar generación; dejar que el RAG responda. **Ojo:** hoy no hay contenido de "pase de caja" en el Vector Store, así que probablemente el RAG responda sin contexto o de forma genérica; para una buena respuesta informativa hay que agregar un documento/trámite al corpus OCI o usar un mensaje fijo temporal.

---

## 7. Ejemplos de conversación esperada

**Caso 1 — un solo turno + confirmación**
```text
Usuario: Genera mi pase de caja para placas ULM738G, 3tc 099
Bot: Voy a generar tu pase de caja:
     - Placas: ULM***
     - Terminación de tarjeta: ***099
     - Factura: No
     ¿Confirmas? Responde "sí" o "cancelar".
Usuario: sí
Bot: Listo, generé tu pase de caja para las placas ULM***:
     https://...
     El enlace es personal; no lo compartas.
```

**Caso 2 — faltan datos (multi-turno) + confirmación**
```text
Usuario: Quiero generar mi pase de caja
Bot: ¿Para qué placas quieres generar el pase de caja? (ejemplo: ULM738G)
Usuario: ULM738G
Bot: Para generar el pase de caja de las placas ULM***, necesito los últimos 3 dígitos de tu tarjeta de circulación (3tc, no la tarjeta completa).
Usuario: 099
Bot: Voy a generar tu pase de caja con placas ULM***, terminación ***099 y sin factura. ¿Confirmas? (sí/no)
Usuario: sí
Bot: Listo, generé tu pase de caja:
     https://...
```

**Caso 3 — consulta informativa (no debe generar pase)**
```text
Usuario: ¿Qué es un pase de caja y para qué sirve?
Bot: (respuesta desde RAG/Vector Store con el trámite correspondiente; no llamar a generarPase)
```

**Caso 4 — error de API**
```text
Usuario: Genera mi pase de caja placas ULM738G 3tc 099
Bot: (muestra confirmación; usuario confirma)
Usuario: sí
Bot: No fue posible generar el pase de caja en este momento: <mensaje controlado de la API>. Verifica los datos o intenta más tarde.
```

**Caso 5 — cancelación**
```text
Usuario: Quiero generar mi pase de caja
Bot: ¿Para qué placas...?
Usuario: cancelar
Bot: Entendido, no generé ningún pase. ¿En qué más puedo ayudarte?
```

---

## 8. Plan de pruebas y despliegue sugerido

### 8.1 Pruebas unitarias (sin red)

- `PaseCajaClient`:
  - Login exitoso (`codigo=1`, `datos.token`) y fallido (`codigo!=1` o sin token).
  - `generarPase` exitoso (`codigo=1`, `datos.url`) y errores (`codigo=-1`, falta `url`, HTTP 500, timeout, JSON inválido).
  - `placas` normalizada a mayúsculas y `3tc` validado; no se llama API si faltan/invalidan.
  - URL debe ser `https://`; no se loguean credenciales ni `3tc`.
- Router/extracción:
  - Frases con `pase de caja` + placas + 3tc; placas con/sin guiones; distintas formas de decir 3tc.
  - Frases informativas sobre pase de caja no activan generación.
  - `pending_action` con respuesta "099" y con cancelación.
- Nodo:
  - Pedir placas, pedir 3tc, confirmación, éxito, error, cancelación, feature flag deshabilitado.
  - Respuesta incluye URL exacta sin pasar por LLM.
  - No se llama a la API sin confirmación; no se exponen credenciales/`3tc` en respuesta ni logs (`caplog`); `3tc` se limpia tras éxito/cancelación/error terminal; idempotencia evita generación duplicada.
- Integración con mocks del grafo (`get_application_stateless` con nodo/client monkeypatcheado) y prueba de conservación de `pending_action`/`pase_caja_status` entre turnos con checkpointer real o simulado (mismo `thread_id`).

### 8.2 Pruebas manuales/staging

- Probar contra el ambiente `-dev` con una placa/3tc de prueba solo cuando el equipo de gobierno lo autorice.
- Verificar que la URL generada abre el pago, su vigencia, y si generar múltiples pases tiene efectos/costos.
- Probar desde `/chat`, `/chat/stream` y webhook Botmaker (cuando el envío saliente esté listo).
- Verificar logs: sin `3tc`, sin password/token, con request-id si la API lo entrega.

### 8.3 Rollout por fases

1. **Fase 0 (preparación):** rotar credenciales del script, confirmar URLs productivas y contrato con gobierno; agregar variables a `.env.example`; documentar.
2. **Fase 1 (cliente + nodo aislado):** implementar `PaseCajaClient`/nodo con flag `PASE_CAJA_ENABLED=false`, pruebas unitarias con mocks.
3. **Fase 2 (router + multi-turno):** detección/extracción, estado pendiente, respuesta determinista; pruebas de conversación.
4. **Fase 3 (activación controlada):** habilitar en staging, probar con caso real; luego producción con monitoreo.
5. **Fase 4 (canales y endurecimiento):** integrar envío de enlace a Botmaker, rate limiting, confirmación si se requiere, observabilidad y actualización documental.

---

## 9. Decisiones abiertas / preguntas para el equipo

1. ¿Cuál es la URL y credenciales **productivas** de pase de caja? El ejemplo apunta a `-dev` y trae credenciales hardcodeadas.
2. ¿La generación de pase tiene costo, caducidad o efectos secundarios? ¿Se puede generar varias veces para la misma placa?
3. ¿El campo `requiere_factura` debe preguntarse siempre o se queda default `"N"`?
4. ¿La API devuelve el formato de placa esperado (mayúsculas, sin guiones)? ¿Acepta vehículos con placas de otros estados?
5. ¿Quién provee/valida el `id_usuario` (`STI-CHAT-BOT-WS`) y si debe variar por canal?
6. ¿Se requiere confirmación explícita del usuario antes de generar el pase (por ejemplo "¿Confirmas generar pase para placas X?")?
7. ¿Cómo se enviará la liga por Botmaker/WhatsApp (texto plano, botón, URL corta) y quién implementa el envío saliente?
8. ¿Política de privacidad/retención para `placas` y `3tc` en logs y checkpoints?
9. ¿Se quiere usar esta misma arquitectura para futuras APIs gubernamentales (patrón de clientes/nodos dedicados + feature flags) o centralizar en un solo "API gateway" interno?

---

## 10. Anexo: hallazgos operativos relevantes

- El servidor actual tiene el chatbot funcionando con RAG OCI y generador OCI Phoenix; no hay Qdrant/Jina/vLLM activos.
- `produccion/migracion_langgraph` es la fuente de verdad; `produccion-original` es copia histórica (útil solo como referencia, p. ej. Botmaker completo).
- `api_query_node.py` y `pase_caja_node.py` usan `requests` síncrono; cualquier integración nueva debe evitar bloquear FastAPI (`asyncio.to_thread` o HTTP async).
- El `.env` actual tiene placeholders inválidos para AppQro2 AES y Botmaker; no asumir que la integración existente funciona solo porque el código esté presente.
- No olvidar actualizar `DOCUMENTACION_SISTEMA_CHATBOT.md` y este documento cuando se implemente la integración.

---

*Fin del panorama y propuesta.*
