# Reporte de Optimización de Tiempos de Respuesta — Reemplazo de GLiNER2 por Router Híbrido (`fast_path_oci`)

> **Proyecto:** Asistente Virtual de Trámites Vehiculares de Querétaro (`migracion_langgraph`)  
> **Servidor:** `qrobotapp01` (`10.0.35.195`, Oracle Linux 9.8, 4 vCPU, 15 GiB RAM, sin GPU)  
> **Fecha:** 2026-12-24  
> **Objetivo:** Reducir la latencia total de respuesta (~13–15 s) y el consumo de memoria RAM eliminando el cuello de botella de GLiNER2 en CPU, sin perder precisión en la clasificación de intenciones ni requerir nuevos permisos IAM en OCI.

---

## 1. Resumen de Resultados (Antes vs. Después)

| Métrica | Antes (`gliner2` en CPU) | Después (`fast_path_oci`) | Mejora |
|---|---|---|---|
| **Latencia de clasificación (saludos/triviales)** | ~6,000 ms | **< 1 ms** | ~6,000× más rápido |
| **Latencia de clasificación (trámites vehiculares)** | ~6,000 ms | **~1 ms** | ~6,000× más rápido |
| **Latencia de clasificación (`off_topic` / ambiguos)** | ~6,000 ms | **~448 ms** | ~13× más rápido |
| **Tiempo total E2E de respuesta (RAG + LLM)** | **~13 – 15 s** | **~7.13 s** | **~50% menos latencia** |
| **RAM usada en el servidor (`qrobotapp01`)** | ~8.5 GiB | **3.8 GiB** | **~4.7 GiB liberados** |
| **RAM disponible en el servidor** | ~6.7 GiB | **11 GiB** | +64% memoria libre |
| **Contenedor `gliner2_service` (`:8300`)** | Activo (2 workers CPU) | **Detenido (`stopped`)** | Disponible para rollback |

---

## 2. Diagnóstico Inicial

1. **Cuello de botella identificado:** El microservicio `gliner2_service` ejecutaba el modelo `deberta-v3-large` (24 capas en `float32`, 2 workers Uvicorn) completamente en **CPU**, consumiendo **~6 segundos por consulta** y **~4.9 GiB de RAM**.
2. **Evaluación de alternativas en OCI (pruebas desde `qrobotapp01` con Instance Principal):**
   * **OCI AI Language (`oci.ai_language`):** Sin acceso (`HTTP 404 NotAuthorizedOrNotFound` — requeriría nuevas policies IAM y entrenamiento de dataset etiquetado). **Descartado.**
   * **Endpoint dedicado actual en OCI Generative AI (Phoenix):** Respondió una mini-clasificación JSON en **448 – 586 ms** utilizando los permisos IAM y el clúster dedicado ya existentes, sin costo adicional ni trámites de infraestructura. **Seleccionado como clasificador de respaldo.**
3. **Orden ineficiente previo:** En `nodes/router_node.py`, incluso los saludos simples (`"hola"`) esperaban primero la llamada HTTP de ~6 s a GLiNER2 antes de evaluarse por regex.

---

## 3. Cambios Realizados en el Código

### 3.1 Nuevo parámetro de configuración (`config/settings.py` y `.env.example`)
Se agregó un *feature flag* para alternar el motor del router sin tocar código y mantener rollback inmediato:

```python
ROUTER_MODE: str = os.getenv("ROUTER_MODE", "fast_path_oci").lower()
OCI_ROUTER_MAX_TOKENS: int = int(os.getenv("OCI_ROUTER_MAX_TOKENS", "15"))
```

Modos soportados:
* `fast_path_oci` *(activo en producción)*: Reglas deterministas (< 5 ms) + mini-clasificación OCI (~450 ms) solo cuando la consulta no tiene marcadores vehiculares.
* `fast_path`: 100% reglas deterministas (< 5 ms) + búsqueda global en OCI Vector Store si hay duda.
* `gliner2`: Comportamiento original llamando a `http://localhost:8300/extract_combined` (para rollback inmediato).

### 3.2 Rediseño por capas de `unified_analyzer_node` (`nodes/router_node.py`)

El flujo del analizador quedó estructurado en **4 capas ordenadas de menor a mayor costo**:

```text
Consulta del usuario
  │
  ├─► Capa 0 (< 1 ms): Flujo pendiente / solicitud directa de Pase de Caja
  │                    + Regex precompilados de triviales (saludo, despedida, agradecimiento, confirmación)
  │
  ├─► Capa 1 (< 5 ms): Extracción determinista (post_process + regex + keywords + fuzzy + TRAMITE_RULES)
  │                    Si categoria == "vehicular" → directo a OCI Vector Store (~1.3 s) → Mistral Phoenix
  │
  └─► Capa 2 (~450 ms): Solo si categoria == "incierto" (sin marcadores vehiculares)
                        Mini-clasificador OCI (_classify_intent_oci_sync, max_tokens=15, temperature=0.0)
                        ├─► off_topic → off_topic_handler (sin Vector Store ni respuesta larga)
                        └─► tramite   → OCI Vector Store (escenario_3_global)
```

Detalles técnicos implementados en `nodes/router_node.py`:
* **Regex precompilados a nivel módulo (`_detect_trivial_intent`):** Detectan `saludo`, `despedida`, `agradecimiento` y `confirmacion` antes de invocar cualquier servicio externo.
* **Mini-clasificador OCI (`_classify_intent_oci_sync`):** Reutiliza el cliente singleton y el signer de **Instance Principal** de `nodes/generator_node.py` (`_load_oci_config` y `_get_oci_client`), ejecutándose con `asyncio.to_thread(...)` para no bloquear el event loop de FastAPI. Ante cualquier error de red, degrada de forma segura a `intent="tramite"`.
* **Ampliación de cobertura en `enhance_with_keywords()`:** Se agregaron 6 bloques de palabras clave que anteriormente dependían de GLiNER2 para garantizar la detección en `escenario_1_directo` en ~1 ms:
  * `accion_dar_alta` (*dar de alta, alta vehicular, emplacar, sacar placas, registrar vehículo...*)
  * `vehiculo_nuevo` (*vehículo nuevo, auto nuevo, carro nuevo, de agencia, 0 km...*)
  * `vehiculo_usado` (*vehículo usado, seminuevo, segunda mano, foráneo, de otro estado...*)
  * `placas_vehiculares` (*placa, placas*)
  * `multa_infraccion` (*multa, infracción, fotomulta, no infracción...*)
  * `cambio_propietario` (*cambio de propietario, cambiar propietario*)

### 3.3 Limpieza operativa en el servidor (`qrobotapp01`)
* Se activó `ROUTER_MODE=fast_path_oci` en `/home/opc/qrobot-qa/produccion/migracion_langgraph/.env`.
* Se corrigió un carácter sobrante (`X`) al final de `OCI_VECTOR_STORE_ID` y se igualó `DB_PASS` con `asistente_postgres`.
* Se reinició `uvicorn` en `0.0.0.0:8090` y se detuvo el contenedor `gliner2_service` (`sudo docker compose stop`).

---

## 4. Evidencia de Validación en `qrobotapp01`

### 4.1 Pruebas unitarias
```bash
pytest -q tests/test_pase_caja_router.py tests/test_rag_local.py
# Resultado: 18 passed in 1.27s
```

### 4.2 Pruebas de pipeline (`check_rag.py --no-generator`)
| Consulta | `intent` | `target_json` | Escenario RAG | Contextos OCI | Latencia Router |
|---|---|---|---|---:|---:|
| `"hola"` | `saludo` | `null` | — | 0 | **< 1 ms** |
| `"requisitos para dar de alta un vehiculo nuevo"` | `tramite` | `veh-alta-nuevo.json` (`0.85`) | `escenario_1_directo` | 3 | **1 ms** |
| `"acabo de comprar un carro de agencia que tengo que sacar"` | `tramite` | `veh-alta-nuevo.json` (`0.75`) | `escenario_1_directo` | 1 | **1 ms** |
| `"cual es la receta de chilaquiles"` | `off_topic` | `null` | — | 0 | **448 ms** |

### 4.3 Prueba E2E en producción (`POST http://localhost:8090/chat`)
* **Consulta:** `"requisitos para dar de alta un vehiculo nuevo"`
* **Resultado:** `scenario: "escenario_1_directo"`, `target_json: "veh-alta-nuevo.json"`, `num_contexts: 3`, `rag_backend: "oci_vector_store"`, `retrieval_latency: 1,381 ms`.
* **Tiempo total (`real`):** **`7.135 s`** (antes ~13–15 s).
* **Memoria del servidor tras detener `gliner2_service`:** `3.8 GiB` usada / `11 GiB` disponible (de `15 GiB` totales).

---

## 5. Procedimiento de Rollback (Inmediato)

Si en algún momento se requiere volver temporalmente a GLiNER2:

```bash
# 1. Levantar nuevamente el contenedor detenido
cd /home/opc/qrobot-qa/produccion/microservicios/gliner2_service
sudo docker compose start

# 2. Cambiar ROUTER_MODE en .env
sed -i 's/^ROUTER_MODE=.*/ROUTER_MODE=gliner2/' /home/opc/qrobot-qa/produccion/migracion_langgraph/.env

# 3. Reiniciar uvicorn en el puerto 8090
cd /home/opc/qrobot-qa/produccion/migracion_langgraph
PID=$(pgrep -f 'uvicorn api.main:app' | head -1)
[ -n "$PID" ] && kill "$PID"
sleep 2
nohup /opt/qrobot/conda/opc/envs/asistente-uia/bin/uvicorn api.main:app \
  --host 0.0.0.0 --port 8090 >> logs/uvicorn.log 2>&1 < /dev/null &
echo $! > logs/uvicorn.pid
```

---

## 6. Siguientes Optimizaciones Opcionales

1. **Ajustar `OCI_MAX_TOKENS`:** Actualmente en `500` tokens; en respuestas largas con varias URLs se puede subir a `650` para evitar cortes al final de enlaces.
2. **Habilitar `systemd` para `uvicorn`:** Garantizar arranque automático del puerto `8090` tras reinicios del servidor.
3. **Respaldar cambios en Git:** Confirmar commit de `config/settings.py`, `nodes/router_node.py` y `.env.example`.
