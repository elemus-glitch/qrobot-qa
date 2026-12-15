"""Carga de trámites canónicos y generación de chunks (9 por trámite)."""
import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List

logger = logging.getLogger(__name__)

TRAMITE_OVERRIDES = {
    "veh-programa-bajate": "veh-baja",
    "veh-programa-regularizate": "veh-refrendo-tenencia",
    "veh-licencia-digital": "veh-gestion-vehiculos-appqro",
    "veh-tarjeta-circulacion-digital": "veh-gestion-vehiculos-appqro",
}


def _build_casos_especiales(nombre: str, casos: Any) -> str:
    if not casos:
        return f"No hay casos especiales documentados para {nombre}."
    if isinstance(casos, list):
        return f"Casos especiales para {nombre}: " + "; ".join(str(c) for c in casos)
    if isinstance(casos, dict):
        partes = [f"Casos especiales para {nombre}:"]
        for caso_key, caso_data in casos.items():
            if caso_data is None:
                continue
            titulo = str(caso_key).replace("_", " ").title()
            if isinstance(caso_data, dict):
                requisitos = caso_data.get("requisitos_adicionales", "")
                observaciones = caso_data.get("observaciones", "")
                partes.append(f"\n{titulo}: {requisitos} {observaciones}")
            else:
                partes.append(f"\n{titulo}: {caso_data}")
        return " ".join(partes)
    return f"Casos especiales para {nombre}: {casos}"


def generate_chunks(data: Dict[str, Any]) -> List[Dict[str, str]]:
    """Genera los 9 chunks canónicos de un trámite."""
    tid = data.get("tramite_id") or data.get("id") or "tramite"
    tid = TRAMITE_OVERRIDES.get(tid, tid)
    nombre = data.get("titulo_tramite") or tid
    info = data.get("info_general") or {}
    costo = data.get("costo") or {}
    contacto = data.get("contacto") or {}
    modalidades = data.get("modalidades") or {}
    presencial = modalidades.get("presencial") or {}
    web = modalidades.get("web") or {}
    app = modalidades.get("app") or {}

    chunks = [
        {
            "aspecto": "descripcion",
            "descripcion": (
                f"{nombre}. {info.get('descripcion', '')} "
                f"Plazo: {info.get('plazo', 'N/A')}. "
                f"Fundamento: {info.get('fundamento_legal', 'N/A')}"
            ),
        },
        {
            "aspecto": "costo",
            "descripcion": (
                f"Costo de {nombre}: Auto ${costo.get('auto', 'N/A')} MXN, "
                f"Moto ${costo.get('moto', 'N/A')} MXN."
            ),
        },
        {
            "aspecto": "contacto",
            "descripcion": (
                f"Contacto {nombre}: Tel {contacto.get('telefono', 'N/A')} / "
                f"{contacto.get('telefono_alternativo', 'N/A')}, "
                f"Email {contacto.get('email', 'N/A')}, "
                f"Horario {contacto.get('horario', 'N/A')}. "
                f"Portal: {contacto.get('portal_ayuda', 'N/A')}"
            ),
        },
        {
            "aspecto": "requisitos_presencial",
            "descripcion": (
                f"Requisitos para {nombre} (presencial):\n"
                + "\n".join(f"- {req}" for req in presencial.get("requisitos", []))
            ),
        },
        {
            "aspecto": "pasos_presencial",
            "descripcion": (
                f"Pasos para {nombre} (presencial):\n"
                + "\n".join(str(p) for p in presencial.get("pasos", []))
                + f"\n\nTiempo: {presencial.get('tiempo_resolucion', 'N/A')}"
            ),
        },
        {
            "aspecto": "ubicaciones",
            "descripcion": (
                f"Ubicaciones para {nombre}:\n"
                + "\n".join(
                    f"- {u.get('nombre', '')}: {u.get('direccion', '')}. {u.get('horario', '')}"
                    for u in presencial.get("ubicaciones", [])
                )
            ),
        },
        {
            "aspecto": "modalidad_web",
            "descripcion": (
                f"Modalidad Web para {nombre}: "
                f"{'Disponible. ' if web.get('disponible') else 'NO disponible. '}"
                f"{web.get('observaciones', '')}"
            ),
        },
        {
            "aspecto": "modalidad_app",
            "descripcion": (
                f"Modalidad App para {nombre}: "
                f"{'Disponible. ' if app.get('disponible') else 'NO disponible. '}"
                f"{app.get('observaciones', '')}"
            ),
        },
        {
            "aspecto": "casos_especiales",
            "descripcion": _build_casos_especiales(nombre, data.get("casos_especiales")),
        },
    ]

    for chunk in chunks:
        chunk["tramite_id"] = tid
        chunk["nombre_tramite"] = nombre
        chunk["text"] = chunk["descripcion"]
        chunk["content"] = chunk["descripcion"]
    return chunks


def load_tramite_documents(tramites_dir: str | Path) -> List[Dict[str, Any]]:
    """Lee los JSON canónicos de un directorio."""
    path = Path(tramites_dir)
    if not path.is_dir():
        logger.warning(f"[TRAMITES] Directorio no encontrado: {path}")
        return []
    docs = []
    for file_path in sorted(path.glob("*.json")):
        try:
            docs.append(json.loads(file_path.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning(f"[TRAMITES] Error leyendo {file_path}: {exc}")
    return docs


def load_chunks(tramites_dir: str | Path) -> List[Dict[str, Any]]:
    """Devuelve todos los chunks de todos los trámites con metadatos."""
    chunks: List[Dict[str, Any]] = []
    for data in load_tramite_documents(tramites_dir):
        source = f"{data.get('tramite_id', 'tramite')}.json"
        for chunk in generate_chunks(data):
            context = {
                **chunk,
                "source": source,
            }
            chunks.append(context)
    return chunks


def get_tramite_titles(tramites_dir: str | Path) -> Dict[str, str]:
    """Mapa tramite_id -> titulo_tramite (para enriquecer resultados OCI)."""
    titles: Dict[str, str] = {}
    for data in load_tramite_documents(tramites_dir):
        tid = data.get("tramite_id")
        if tid:
            titles[tid] = data.get("titulo_tramite") or tid
    return titles


def iter_chunks(chunks: Iterable[Dict[str, Any]]) -> Iterable[str]:
    for chunk in chunks:
        yield chunk.get("descripcion") or chunk.get("text") or ""
