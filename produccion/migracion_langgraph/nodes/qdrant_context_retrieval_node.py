"""Dispatcher de retrieval RAG.

Conserva el nombre histórico ``qdrant_context_retrieval_node`` y la clave de
estado ``qdrant_contexts`` para no romper el grafo ni ``context_builder_node``.

Backends disponibles (configurables con ``RAG_BACKEND``):
- ``local``: TF-IDF sobre los JSON canónicos en ``TRAMITES_DIR``.
- ``oci_vector_store``: búsqueda semántica contra OCI Generative AI Vector Store.
- ``oci_object_storage``: descarga y ranking de documentos de un bucket OCI.
- ``legacy``: sin contexto documental (comportamiento anterior al RAG).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

from config.settings import settings
from state.schema import PipelineState

logger = logging.getLogger(__name__)


def _empty_result(backend: str, scenario: str, **extra: Any) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"backend": backend, "num_contexts": 0}
    meta.update(extra)
    return {
        "qdrant_contexts": [],
        "retrieval_scenario": scenario,
        "qdrant_metadata": meta,
    }


def _run_local(state: PipelineState) -> Dict[str, Any]:
    from nodes.retrieval_local_tramites import retrieve_local_tramites

    return retrieve_local_tramites(dict(state))


def _run_oci_vector_store(state: PipelineState) -> Dict[str, Any]:
    from nodes.retrieval_oci_vector_store import retrieve_oci_vector_store

    return retrieve_oci_vector_store(dict(state))


def _run_oci_object_storage(state: PipelineState) -> Dict[str, Any]:
    from nodes.retrieval_oci_object_storage import retrieve_oci_object_storage

    return retrieve_oci_object_storage(dict(state))


async def _dispatch(backend: str, state: PipelineState) -> Dict[str, Any]:
    if backend == "local":
        return await asyncio.to_thread(_run_local, state)
    if backend == "oci_vector_store":
        return await asyncio.to_thread(_run_oci_vector_store, state)
    if backend == "oci_object_storage":
        return await asyncio.to_thread(_run_oci_object_storage, state)
    return _empty_result(backend or "legacy", "sin_contexto_vectorial")


async def qdrant_context_retrieval_node(state: PipelineState) -> Dict[str, Any]:
    start = time.time()
    backend = (settings.RAG_BACKEND or "oci_vector_store").strip().lower()
    if backend in ("", "none", "disabled"):
        backend = "legacy"

    # Validaciones de configuración de backends OCI
    if backend == "oci_vector_store" and not (settings.OCI_VECTOR_STORE_ENABLED and settings.OCI_VECTOR_STORE_ID):
        logger.warning("[RETRIEVAL] RAG_BACKEND=oci_vector_store sin OCI_VECTOR_STORE_ENABLED/ID configurado")
        if settings.RAG_FALLBACK_LOCAL:
            result = await _dispatch("local", state)
            result.setdefault("qdrant_metadata", {})["fallback_from"] = "oci_vector_store"
            result["qdrant_metadata"]["fallback_reason"] = "config_incompleta"
            return result
        return _empty_result("oci_vector_store", "sin_contexto_vectorial", error="config_incompleta")

    if backend == "oci_object_storage" and not (
        settings.OCI_OBJECT_STORAGE_ENABLED
        and settings.OCI_OBJECT_STORAGE_NAMESPACE
        and settings.OCI_OBJECT_STORAGE_BUCKET
    ):
        logger.warning("[RETRIEVAL] RAG_BACKEND=oci_object_storage sin namespace/bucket configurado")
        if settings.RAG_FALLBACK_LOCAL:
            result = await _dispatch("local", state)
            result.setdefault("qdrant_metadata", {})["fallback_from"] = "oci_object_storage"
            result["qdrant_metadata"]["fallback_reason"] = "config_incompleta"
            return result
        return _empty_result("oci_object_storage", "sin_contexto_vectorial", error="config_incompleta")

    try:
        result = await _dispatch(backend, state)
    except Exception as exc:
        logger.error(f"[RETRIEVAL] Error en backend {backend}: {exc}", exc_info=True)
        if settings.RAG_FALLBACK_LOCAL and backend != "local":
            result = await _dispatch("local", state)
            result.setdefault("qdrant_metadata", {})["fallback_from"] = backend
            result["qdrant_metadata"]["fallback_reason"] = str(exc)
        else:
            result = _empty_result(backend, "sin_contexto_vectorial", error=str(exc))

    latency_ms = (time.time() - start) * 1000
    meta = result.setdefault("qdrant_metadata", {})
    meta.setdefault("requested_backend", backend)
    meta.setdefault("backend_used", meta.get("backend", backend))
    meta.setdefault("latency_ms_total", latency_ms)
    if not result.get("qdrant_contexts") and backend != "legacy" and settings.RAG_FALLBACK_LOCAL:
        # Si el backend seleccionado no devolvió contextos (p. ej. índice vacío o
        # suspensión OCI), usar los trámites canónicos locales como respaldo.
        local_result = await _dispatch("local", state)
        if local_result.get("qdrant_contexts"):
            local_meta = local_result.setdefault("qdrant_metadata", {})
            local_meta["fallback_from"] = backend
            local_meta["fallback_reason"] = meta.get("error") or "sin_resultados"
            local_meta.setdefault("requested_backend", backend)
            local_meta.setdefault("backend_used", "local")
            return local_result

    logger.info(
        f"[RETRIEVAL] backend={backend}, scenario={result.get('retrieval_scenario')}, "
        f"contexts={len(result.get('qdrant_contexts', []))}, latency={latency_ms:.0f}ms"
    )
    return result
