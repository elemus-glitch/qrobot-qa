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
