"""Retrieval contra OCI Generative AI Vector Store (API OpenAI-compatible)."""
from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import time
from typing import Any, Dict, List, Optional

import oci
import requests

from config.settings import settings
from rag.contexts import (
    extract_oci_item_text,
    make_context,
    normalize_oci_attributes,
    parse_oci_chunk_text,
    resolve_tramite_id,
)
from rag.scenarios import map_aspectos, select_contexts

logger = logging.getLogger(__name__)


def _load_oci_config() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    config_path = pathlib.Path(settings.OCI_PHOENIX_CONFIG_PATH)
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"[OCI_RAG] No se pudo leer {config_path}: {exc}")
    if settings.OCI_REGION:
        cfg["region"] = settings.OCI_REGION
    if settings.OCI_COMPARTMENT_ID:
        cfg["compartment_id"] = settings.OCI_COMPARTMENT_ID
    return cfg


def _build_filters(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not settings.OCI_VECTOR_STORE_USE_FILTERS:
        return None
    target = state.get("target_json")
    if not target:
        return None
    tid = resolve_tramite_id(target)
    if not tid:
        return None
    return {"type": "eq", "key": "tramite_id", "value": tid}


def _normalize_oci_item(
    item: Dict[str, Any],
    titles: Dict[str, str],
    default_aspecto: str = "completo",
) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    raw_text = extract_oci_item_text(item)
    if not raw_text:
        return None
    attrs = normalize_oci_attributes(item)
    source = item.get("filename") or item.get("file_name") or item.get("source") or item.get("file_id")
    text, header_title, header_aspect = parse_oci_chunk_text(raw_text, source)
    if not text:
        return None
    tramite_id = attrs.get("tramite_id") or attrs.get("tramite") or source
    nombre = (
        attrs.get("nombre_tramite")
        or attrs.get("titulo")
        or attrs.get("title")
        or header_title
    )
    aspecto = (
        attrs.get("aspecto")
        or attrs.get("section")
        or header_aspect
        or default_aspecto
    )
    descripcion = attrs.get("descripcion") if isinstance(attrs.get("descripcion"), str) else text
    return make_context(
        text,
        tramite_id=tramite_id,
        nombre_tramite=nombre,
        aspecto=aspecto,
        descripcion=descripcion,
        score=float(item.get("score") or 0.0),
        source=source,
        known_titles=titles,
        extra={
            "file_id": item.get("file_id"),
            "attributes": attrs,
            "backend": "oci_vector_store",
        },
    )


def _search_sync(query: str, state: Dict[str, Any]) -> List[Dict[str, Any]]:
    cfg = _load_oci_config()
    store_id = settings.OCI_VECTOR_STORE_ID
    if not store_id:
        raise RuntimeError("OCI_VECTOR_STORE_ID no está configurado")

    compartment_id = cfg.get("compartment_id") or settings.OCI_COMPARTMENT_ID
    if not compartment_id:
        raise RuntimeError("compartment_id no disponible para OCI Vector Store")

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    url = f"{settings.OCI_VECTOR_STORE_ENDPOINT.rstrip('/')}/vector_stores/{store_id}/search"
    payload: Dict[str, Any] = {
        "query": query,
        "max_num_results": max(1, min(50, settings.OCI_VECTOR_STORE_TOP_K)),
    }
    filters = _build_filters(state)
    if filters:
        payload["filters"] = filters

    resp = requests.post(
        url,
        json=payload,
        headers={
            "Content-Type": "application/json",
            "opc-compartment-id": compartment_id,
        },
        auth=signer,
        timeout=settings.OCI_VECTOR_STORE_TIMEOUT,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"OCI Vector Store search HTTP {resp.status_code}: {resp.text[:500]}")
    data = resp.json()
    items = data.get("data") or data.get("results") or []
    if isinstance(items, dict):
        items = [items]
    return items if isinstance(items, list) else []


def retrieve_oci_vector_store(state: Dict[str, Any]) -> Dict[str, Any]:
    start = time.time()
    query = (state.get("query_original") or "").strip()
    if not query:
        return {
            "qdrant_contexts": [],
            "retrieval_scenario": "no_query",
            "qdrant_metadata": {"backend": "oci_vector_store", "error": "no_query"},
        }

    raw_items = _search_sync(query, state)
    aspects = set(map_aspectos(state.get("aspectos_interes") or []))

    contexts: List[Dict[str, Any]] = []
    for item in raw_items:
        ctx = _normalize_oci_item(item, {})
        if not ctx:
            continue
        if ctx.get("aspecto") in aspects or ctx.get("aspecto") == "completo":
            # pequeño boost de orden, igual que en el backend local
            pass
        original_score = float(ctx.get("score") or 0.0)
        boosted_score = original_score + (0.15 if ctx.get("aspecto") in aspects else 0.0)
        ctx["_rank_score"] = boosted_score
        contexts.append(ctx)

    contexts.sort(key=lambda c: float(c.get("_rank_score") or 0.0), reverse=True)
    for ctx in contexts:
        ctx.pop("_rank_score", None)

    selected, scenario = select_contexts(contexts, state)
    latency_ms = (time.time() - start) * 1000
    logger.info(
        f"[RETRIEVAL_OCI_VS] scenario={scenario}, contexts={len(selected)}, "
        f"latency={latency_ms:.0f}ms, items={len(raw_items)}"
    )
    return {
        "qdrant_contexts": selected,
        "retrieval_scenario": scenario,
        "qdrant_metadata": {
            "backend": "oci_vector_store",
            "scenario": scenario,
            "num_contexts": len(selected),
            "raw_items": len(raw_items),
            "vector_store_id": settings.OCI_VECTOR_STORE_ID,
            "target_json": state.get("target_json"),
            "confidence": state.get("confidence", 0.0),
            "ambiguous": state.get("ambiguous", False),
            "latency_ms": latency_ms,
        },
    }


async def retrieve_from_oci_vector_store(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = await asyncio.to_thread(retrieve_oci_vector_store, state)
    return result.get("qdrant_contexts", [])
