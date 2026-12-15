"""Retrieval desde documentos en un bucket de OCI Object Storage."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

import oci

from config.settings import settings
from rag.contexts import filename_stem, make_context, resolve_tramite_id
from rag.scenarios import map_aspectos, select_contexts
from rag.text_index import DocumentIndex, split_text
from rag.tramites import generate_chunks, get_tramite_titles

logger = logging.getLogger(__name__)

_SUPPORTED_EXTENSIONS = (".txt", ".md", ".markdown", ".json", ".html", ".htm", ".pdf")
_CACHE: Dict[str, Any] = {"key": None, "index": None, "titles": {}, "loaded_at": 0.0}


def _get_os_client() -> oci.object_storage.ObjectStorageClient:
    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    return oci.object_storage.ObjectStorageClient(
        {"region": settings.OCI_OBJECT_STORAGE_REGION},
        signer=signer,
    )


def _list_objects(client: oci.object_storage.ObjectStorageClient, namespace: str, bucket: str, prefix: str) -> List[Dict[str, Any]]:
    objects: List[Dict[str, Any]] = []
    start: Optional[str] = None
    while True:
        kwargs: Dict[str, Any] = {}
        if prefix:
            kwargs["prefix"] = prefix
        if start:
            kwargs["start"] = start
        response = client.list_objects(namespace, bucket, **kwargs)
        page_objects = response.data.objects or []
        for obj in page_objects:
            name = getattr(obj, "name", "") or ""
            if not name or name.endswith("/"):
                continue
            objects.append({"name": name, "size": getattr(obj, "size", 0) or 0})
        start = getattr(response.data, "next_start_with", None)
        if not start:
            break
    return objects


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def _extract_pdf_text(raw: bytes) -> List[str]:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except Exception:
            logger.warning("[RETRIEVAL_OS] PDF recibido pero no hay pypdf/PyPDF2 instalado; se omite")
            return []
    try:
        import io

        reader = PdfReader(io.BytesIO(raw))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        return [p for p in pages if p]
    except Exception as exc:
        logger.warning(f"[RETRIEVAL_OS] Error extrayendo PDF: {exc}")
        return []


def _parse_object_to_contexts(
    name: str,
    raw: bytes,
    titles: Dict[str, str],
) -> List[Dict[str, Any]]:
    lower = name.lower()
    stem = filename_stem(name)
    known_ids = set(titles.keys())
    tramite_id = resolve_tramite_id(stem, known_ids)
    title = titles.get(tramite_id) or stem or name
    contexts: List[Dict[str, Any]] = []

    if lower.endswith(".json"):
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = None
        if isinstance(data, dict) and data.get("tramite_id") and data.get("titulo_tramite"):
            for chunk in generate_chunks(data):
                contexts.append(
                    make_context(
                        chunk["descripcion"],
                        tramite_id=chunk["tramite_id"],
                        nombre_tramite=chunk["nombre_tramite"],
                        aspecto=chunk["aspecto"],
                        score=0.0,
                        source=name,
                        known_titles=titles,
                        extra={"backend": "oci_object_storage"},
                    )
                )
            return contexts
        text = json.dumps(data, ensure_ascii=False, indent=2) if data is not None else raw.decode("utf-8", errors="ignore")
    elif lower.endswith((".html", ".htm")):
        text = _strip_html(raw.decode("utf-8", errors="ignore"))
    elif lower.endswith(".pdf"):
        pages = _extract_pdf_text(raw)
        text = "\n\n".join(pages)
        if not text:
            return []
    else:
        text = raw.decode("utf-8", errors="ignore")

    for idx, piece in enumerate(split_text(text)):
        contexts.append(
            make_context(
                piece,
                tramite_id=tramite_id or stem,
                nombre_tramite=title,
                aspecto="completo",
                score=0.0,
                source=f"{name}#chunk-{idx + 1}" if idx else name,
                known_titles=titles,
                extra={"backend": "oci_object_storage", "object_name": name},
            )
        )
    return contexts


def _fetch_documents_sync() -> List[Dict[str, Any]]:
    namespace = settings.OCI_OBJECT_STORAGE_NAMESPACE
    bucket = settings.OCI_OBJECT_STORAGE_BUCKET
    if not namespace or not bucket:
        raise RuntimeError("OCI_OBJECT_STORAGE_NAMESPACE y OCI_OBJECT_STORAGE_BUCKET son obligatorios")
    prefix = settings.OCI_OBJECT_STORAGE_PREFIX or ""
    titles = get_tramite_titles(settings.TRAMITES_DIR)
    client = _get_os_client()

    contexts: List[Dict[str, Any]] = []
    for obj in _list_objects(client, namespace, bucket, prefix):
        name = obj["name"]
        if not name.lower().endswith(_SUPPORTED_EXTENSIONS):
            continue
        size = obj.get("size") or 0
        if size and size > settings.OCI_OBJECT_STORAGE_MAX_OBJECT_BYTES:
            logger.warning(f"[RETRIEVAL_OS] Objeto demasiado grande, se omite: {name} ({size} bytes)")
            continue
        try:
            raw = client.get_object(namespace, bucket, name).data.content
            if not isinstance(raw, bytes):
                raw = bytes(raw)
            contexts.extend(_parse_object_to_contexts(name, raw, titles))
        except Exception as exc:
            logger.warning(f"[RETRIEVAL_OS] Error leyendo {name}: {exc}")
    return contexts


def _get_index() -> tuple[DocumentIndex, List[Dict[str, Any]]]:
    key = (
        settings.OCI_OBJECT_STORAGE_NAMESPACE,
        settings.OCI_OBJECT_STORAGE_BUCKET,
        settings.OCI_OBJECT_STORAGE_PREFIX,
    )
    now = time.time()
    if (
        _CACHE["index"] is not None
        and _CACHE["key"] == key
        and (now - _CACHE["loaded_at"]) < settings.OCI_OBJECT_STORAGE_REFRESH_SECONDS
    ):
        return _CACHE["index"], _CACHE["chunks"]

    chunks = _fetch_documents_sync()
    index = DocumentIndex(chunks)
    _CACHE.update({"key": key, "index": index, "chunks": chunks, "loaded_at": now})
    return index, chunks


def retrieve_oci_object_storage(state: Dict[str, Any]) -> Dict[str, Any]:
    start = time.time()
    query = (state.get("query_original") or "").strip()
    if not query:
        return {
            "qdrant_contexts": [],
            "retrieval_scenario": "no_query",
            "qdrant_metadata": {"backend": "oci_object_storage", "error": "no_query"},
        }

    index, _ = _get_index()
    if not len(index):
        return {
            "qdrant_contexts": [],
            "retrieval_scenario": "sin_contexto_vectorial",
            "qdrant_metadata": {"backend": "oci_object_storage", "num_contexts": 0},
        }

    aspects = set(map_aspectos(state.get("aspectos_interes") or []))
    top_k = max(settings.RAG_TOP_K, 10)
    ranked_raw = index.search(query, top_k=top_k, aspect_boost=aspects)
    ranked: List[Dict[str, Any]] = []
    for ctx, score in ranked_raw:
        ctx = dict(ctx)
        ctx["score"] = float(score)
        ranked.append(ctx)

    selected, scenario = select_contexts(ranked, state)
    latency_ms = (time.time() - start) * 1000
    logger.info(
        f"[RETRIEVAL_OCI_OS] scenario={scenario}, contexts={len(selected)}, "
        f"latency={latency_ms:.0f}ms"
    )
    return {
        "qdrant_contexts": selected,
        "retrieval_scenario": scenario,
        "qdrant_metadata": {
            "backend": "oci_object_storage",
            "scenario": scenario,
            "num_contexts": len(selected),
            "bucket": settings.OCI_OBJECT_STORAGE_BUCKET,
            "prefix": settings.OCI_OBJECT_STORAGE_PREFIX,
            "target_json": state.get("target_json"),
            "confidence": state.get("confidence", 0.0),
            "ambiguous": state.get("ambiguous", False),
            "latency_ms": latency_ms,
        },
    }


async def retrieve_from_object_storage(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = await asyncio.to_thread(retrieve_oci_object_storage, state)
    return result.get("qdrant_contexts", [])
