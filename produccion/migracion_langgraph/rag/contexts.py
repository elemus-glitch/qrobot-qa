"""Normalización de contextos al contrato que consume context_builder."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Dict, Optional


def filename_stem(value: Optional[str]) -> str:
    if not value:
        return ""
    raw = str(value).split("#", 1)[0]
    name = PurePosixPath(raw.replace("\\", "/")).name
    for ext in (".json", ".md", ".markdown", ".txt", ".html", ".htm", ".pdf"):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def resolve_tramite_id(raw_value: Optional[str], known_ids: Optional[set] = None) -> str:
    stem = filename_stem(raw_value).strip()
    if not stem:
        return ""
    known = sorted(known_ids or [], key=len, reverse=True)
    for tid in known:
        if stem == tid or stem.startswith(tid + "_") or stem.startswith(tid + "-") or stem.endswith("_" + tid):
            return tid
        if tid in stem:
            return tid
    # Quitar sufijos de chunk habituales: _chunk_01, -001, etc.
    cleaned = re.sub(r"([_-](chunk|part|fragmento)?[_-]?\d+)$", "", stem, flags=re.IGNORECASE)
    return cleaned or stem


def make_context(
    text: str,
    *,
    tramite_id: Optional[str] = None,
    nombre_tramite: Optional[str] = None,
    aspecto: Optional[str] = None,
    descripcion: Optional[str] = None,
    score: float = 0.0,
    source: Optional[str] = None,
    known_titles: Optional[Dict[str, str]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    known_titles = known_titles or {}
    raw_tramite = tramite_id or source or nombre_tramite or "documento"
    resolved = resolve_tramite_id(raw_tramite, set(known_titles.keys()))
    title = nombre_tramite or known_titles.get(resolved) or resolved or "Documento"
    body = descripcion or text or ""
    ctx: Dict[str, Any] = {
        "tramite_id": resolved or filename_stem(source) or "documento",
        "nombre_tramite": title,
        "aspecto": aspecto or "completo",
        "descripcion": body,
        "text": body,
        "content": body,
        "score": float(score or 0.0),
        "source": source or tramite_id or "documento",
    }
    if extra:
        for key, value in extra.items():
            if value is not None:
                ctx[key] = value
    return ctx


def normalize_oci_attributes(item: Dict[str, Any]) -> Dict[str, Any]:
    attrs = item.get("attributes") or item.get("metadata") or {}
    if not isinstance(attrs, dict):
        return {}
    return {str(k): v for k, v in attrs.items()}


def extract_oci_item_text(item: Dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        pieces = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                text = part.get("text") or part.get("content")
                if text:
                    pieces.append(str(text))
        return "\n".join(pieces).strip()
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "").strip()
    return str(item.get("text") or "").strip()


_OCI_CHUNK_HEADER_RE = re.compile(
    r"^(?P<file>[^\n:]+\.(?:md|markdown|txt|html?|json|pdf)):\s*(?P<rest>.*?)\s*$",
    re.IGNORECASE,
)
_OCI_ASPECT_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def parse_oci_chunk_text(text: str, source: Optional[str] = None) -> tuple[str, Optional[str], Optional[str]]:
    """Separa el encabezado que OCI antepone a cada chunk (archivo: título: aspecto).

    Los documentos Markdown generados por ``prepare_oci_rag_documents.py`` se
    indexan con encabezados como
    ``tramites/veh-alta-nuevo.md: Alta de Vehículo Nuevo...: requisitos_presencial``.
    Devuelve ``(cuerpo, titulo, aspecto)``; si no hay encabezado reconocible
    devuelve el texto original sin modificar.
    """
    raw = (text or "").strip()
    if not raw:
        return "", None, None

    first, sep, rest = raw.partition("\n")
    match = _OCI_CHUNK_HEADER_RE.match(first)
    if not match:
        return raw, None, None

    if source:
        header_file = match.group("file").strip().replace("\\", "/")
        expected = str(source).strip().replace("\\", "/")
        if header_file != expected and PurePosixPath(header_file).name != PurePosixPath(expected).name:
            return raw, None, None

    remainder = match.group("rest").strip()
    title: Optional[str] = None
    aspect: Optional[str] = None
    if ":" in remainder:
        maybe_title, maybe_aspect = remainder.rsplit(":", 1)
        candidate_aspect = maybe_aspect.strip()
        if _OCI_ASPECT_RE.match(candidate_aspect):
            title = maybe_title.strip() or None
            aspect = candidate_aspect
        else:
            title = remainder or None
    elif remainder:
        title = remainder

    body = rest.strip() if sep else ""
    if not body:
        return raw, title, aspect
    return body, title, aspect
