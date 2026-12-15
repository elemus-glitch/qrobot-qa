"""Retrieval local TF-IDF sobre los JSON canónicos de producción/tramites."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List

from config.settings import settings
from rag.contexts import make_context
from rag.scenarios import map_aspectos, select_contexts
from rag.text_index import DocumentIndex
from rag.tramites import get_tramite_titles, load_chunks

logger = logging.getLogger(__name__)

_CACHE: Dict[str, Any] = {"key": None, "index": None, "titles": {}, "loaded_at": 0.0}


def _get_index() -> tuple[DocumentIndex, Dict[str, str], List[Dict[str, Any]]]:
    tramites_dir = Path(settings.TRAMITES_DIR)
    key = (str(tramites_dir), settings.RAG_MAX_CONTEXT_CHARS)
    if _CACHE["index"] is not None and _CACHE["key"] == key:
        return _CACHE["index"], _CACHE["titles"], _CACHE["chunks"]

    chunks = load_chunks(tramites_dir)
    titles = get_tramite_titles(tramites_dir)
    index = DocumentIndex(chunks)
    _CACHE.update({"key": key, "index": index, "titles": titles, "chunks": chunks, "loaded_at": time.time()})
    return index, titles, chunks


def retrieve_local_tramites(state: Dict[str, Any]) -> Dict[str, Any]:
    start = time.time()
    query = (state.get("query_original") or "").strip()
    if not query:
        return {
            "qdrant_contexts": [],
            "retrieval_scenario": "no_query",
            "qdrant_metadata": {"backend": "local", "error": "no_query"},
        }

    index, titles, chunks = _get_index()
    if not len(index):
        return {
            "qdrant_contexts": [],
            "retrieval_scenario": "sin_contexto_vectorial",
            "qdrant_metadata": {"backend": "local", "num_contexts": 0},
        }

    aspectos = map_aspectos(state.get("aspectos_interes") or [])
    boosted = set(aspectos)
    top_k = max(settings.RAG_TOP_K, 10)

    ranked_raw = index.search(query, top_k=top_k, aspect_boost=boosted)
    ranked: List[Dict[str, Any]] = []
    for ctx, score in ranked_raw:
        ranked.append(
            make_context(
                ctx.get("descripcion", ""),
                tramite_id=ctx.get("tramite_id"),
                nombre_tramite=ctx.get("nombre_tramite"),
                aspecto=ctx.get("aspecto"),
                score=score,
                source=ctx.get("source"),
                known_titles=titles,
                extra={"backend": "local"},
            )
        )

    contexts, scenario = select_contexts(ranked, state)
    latency_ms = (time.time() - start) * 1000
    logger.info(
        f"[RETRIEVAL_LOCAL] scenario={scenario}, contexts={len(contexts)}, "
        f"latency={latency_ms:.0f}ms"
    )
    return {
        "qdrant_contexts": contexts,
        "retrieval_scenario": scenario,
        "qdrant_metadata": {
            "backend": "local",
            "scenario": scenario,
            "num_contexts": len(contexts),
            "target_json": state.get("target_json"),
            "confidence": state.get("confidence", 0.0),
            "ambiguous": state.get("ambiguous", False),
            "aspectos": aspectos,
            "latency_ms": latency_ms,
        },
    }
