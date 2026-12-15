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

# Claves conocidas de la estructura canónica. Todo lo que no esté aquí se
# renderiza como información adicional para no perder datos si el JSON cambia.
_TOP_LEVEL_KEYS = {
    "tramite_id",
    "id",
    "titulo_tramite",
    "info_general",
    "costo",
    "contacto",
    "modalidades",
    "casos_especiales",
}
_INFO_KEYS = {"descripcion", "plazo", "fundamento_legal"}
_COSTO_KEYS = {"auto", "moto", "moneda"}
_CONTACTO_KEYS = {"telefono", "telefono_alternativo", "email", "horario", "portal_ayuda"}
_PRESENCIAL_KEYS = {
    "disponible",
    "tiempo_resolucion",
    "pasos",
    "requisitos",
    "ubicaciones",
    "enlaces",
    "observaciones",
}



def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_text(value: Any, default: str = "") -> str:
    """Convierte cualquier valor JSON a texto legible sin lanzar excepciones."""
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip()
        return text if text else default
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, (int, float)):
        return str(value)
    text = _render_generic(value)
    return text if text else default


def _render_generic(value: Any, level: int = 0) -> str:
    """Renderizado genérico y recursivo para estructuras JSON arbitrarias."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        parts: List[str] = []
        for item in value:
            if _is_empty(item):
                continue
            text = _render_generic(item, level + 1)
            if not text:
                continue
            if "\n" in text:
                text = text.replace("\n", "\n  ")
            parts.append(f"{'  ' * level}- {text}")
        return "\n".join(parts)
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if _is_empty(item):
                continue
            label = str(key).replace("_", " ").strip()
            if label:
                label = label[0].upper() + label[1:]
            text = _render_generic(item, level + 1)
            if not text:
                continue
            if "\n" in text:
                parts.append(f"{'  ' * level}{label}:\n{text}")
            else:
                parts.append(f"{'  ' * level}{label}: {text}")
        return "\n".join(parts)
    return str(value)


def _render_field(value: Any) -> str:
    """Texto en una línea para campos simples/compuestos."""
    return _render_generic(value).replace("\n", "; ").strip()


def _format_list_items(value: Any) -> List[str]:
    """Convierte listas (o valores sueltos) en viñetas de texto."""
    if _is_empty(value):
        return []
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = [value]
    rendered: List[str] = []
    for item in items:
        if _is_empty(item):
            continue
        if isinstance(item, str):
            rendered.append(f"- {item.strip()}")
        elif isinstance(item, dict):
            text = _render_generic(item)
            if text:
                rendered.append("- " + text.replace("\n", "\n  "))
        else:
            text = _render_generic(item)
            if text:
                rendered.append(f"- {text}")
    return rendered


def _format_location(value: Any) -> str:
    """Formatea una ubicación en formato legible (dict, str o estructura libre)."""
    if isinstance(value, dict):
        if any(key in value for key in ("nombre", "direccion", "horario")):
            nombre = _as_text(value.get("nombre"))
            direccion = _as_text(value.get("direccion"))
            horario = _as_text(value.get("horario"))
            line = f"- {nombre}: {direccion}. {horario}".rstrip()
            extras = {
                key: item
                for key, item in value.items()
                if key not in ("nombre", "direccion", "horario") and not _is_empty(item)
            }
            if extras:
                line = f"{line}. {_render_field(extras)}"
            return line
        text = _render_generic(value)
        return f"- {text}".replace("\n", "\n  ")
    if isinstance(value, str):
        return f"- {value.strip()}"
    text = _render_generic(value)
    return f"- {text}".replace("\n", "\n  ") if text else ""


def _build_modality_description(nombre: str, etiqueta: str, raw: Any) -> str:
    if isinstance(raw, dict):
        disponible = "Disponible. " if raw.get("disponible") else "NO disponible. "
        observaciones = _as_text(raw.get("observaciones"))
        line = f"Modalidad {etiqueta} para {nombre}: {disponible}{observaciones}".strip()
        extras = {
            key: value
            for key, value in raw.items()
            if key not in ("disponible", "observaciones") and not _is_empty(value)
        }
        if extras:
            line = f"{line}\n{_render_generic(extras)}".strip()
        return line
    if not _is_empty(raw):
        return f"Modalidad {etiqueta} para {nombre}: {_render_generic(raw)}"
    return f"Modalidad {etiqueta} para {nombre}: NO disponible."


def _build_presencial_extras(presencial: Dict[str, Any]) -> str:
    """Incluye campos extra/renombrados de la modalidad presencial."""
    extras = {
        key: value
        for key, value in presencial.items()
        if key not in _PRESENCIAL_KEYS and not _is_empty(value)
    }
    return _render_generic(extras) if extras else ""


def _build_presencial_observaciones(presencial: Dict[str, Any]) -> str:
    parts: List[str] = []
    observaciones = _as_text(presencial.get("observaciones"))
    if observaciones:
        parts.append(f"Observaciones: {observaciones}")
    enlaces = presencial.get("enlaces")
    if not _is_empty(enlaces):
        parts.append("Enlaces:\n" + _render_generic(enlaces))
    return "\n".join(parts)


def _build_casos_especiales(nombre: str, casos: Any) -> str:
    if _is_empty(casos):
        return f"No hay casos especiales documentados para {nombre}."
    if isinstance(casos, dict):
        partes = [f"Casos especiales para {nombre}:"]
        for caso_key, caso_data in casos.items():
            if _is_empty(caso_data):
                continue
            titulo = str(caso_key).replace("_", " ").strip().title()
            if isinstance(caso_data, dict):
                contenido: List[str] = []
                requisitos = _as_text(caso_data.get("requisitos_adicionales"))
                observaciones = _as_text(caso_data.get("observaciones"))
                if requisitos:
                    contenido.append(requisitos)
                if observaciones:
                    contenido.append(observaciones)
                extras = {
                    key: value
                    for key, value in caso_data.items()
                    if key not in ("requisitos_adicionales", "observaciones")
                    and not _is_empty(value)
                }
                if extras:
                    contenido.append(_render_generic(extras))
                if not contenido:
                    contenido.append(_render_generic(caso_data))
                partes.append(f"\n{titulo}: " + " ".join(contenido))
            else:
                partes.append(f"\n{titulo}: {_render_generic(caso_data)}")
        return "\n".join(partes)
    if isinstance(casos, (list, tuple)):
        items = _format_list_items(casos)
        if items:
            return f"Casos especiales para {nombre}:\n" + "\n".join(items)
    return f"Casos especiales para {nombre}: {_render_generic(casos)}"


def generate_chunks(data: Dict[str, Any]) -> List[Dict[str, str]]:
    """Genera los 9 chunks canónicos de un trámite tolerando JSON variables."""
    if not isinstance(data, dict):
        data = {"contenido": data} if not _is_empty(data) else {}

    raw_tid = data.get("tramite_id") or data.get("id")
    tid = _as_text(raw_tid, "tramite")
    tid = TRAMITE_OVERRIDES.get(tid, tid)
    nombre = _as_text(data.get("titulo_tramite"), tid)

    info_raw = data.get("info_general")
    info = _as_dict(info_raw)
    costo_raw = data.get("costo")
    costo = _as_dict(costo_raw)
    contacto_raw = data.get("contacto")
    contacto = _as_dict(contacto_raw)
    modalidades_raw = data.get("modalidades")
    modalidades = _as_dict(modalidades_raw)

    presencial_raw = modalidades.get("presencial")
    presencial = _as_dict(presencial_raw)
    web_raw = modalidades.get("web")
    app_raw = modalidades.get("app")

    # --- descripción + campos desconocidos ---
    if info:
        descripcion = (
            f"{nombre}. {_as_text(info.get('descripcion'))} "
            f"Plazo: {_as_text(info.get('plazo'), 'N/A')}. "
            f"Fundamento: {_as_text(info.get('fundamento_legal'), 'N/A')}"
        )
        info_extra = {
            key: value
            for key, value in info.items()
            if key not in _INFO_KEYS and not _is_empty(value)
        }
        if info_extra:
            descripcion += "\nInformación adicional:\n" + _render_generic(info_extra)
    elif not _is_empty(info_raw):
        descripcion = f"{nombre}. Información general:\n{_render_generic(info_raw)}"
    else:
        descripcion = f"{nombre}. Sin información general documentada."

    unknown_top = {
        key: value
        for key, value in data.items()
        if key not in _TOP_LEVEL_KEYS and key != "contenido" and not _is_empty(value)
    }
    if "contenido" in data and not _is_empty(data.get("contenido")):
        unknown_top["contenido"] = data.get("contenido")
    if unknown_top:
        descripcion += "\nDatos adicionales del trámite:\n" + _render_generic(unknown_top)

    # --- costo ---
    if costo:
        desc_costo = (
            f"Costo de {nombre}: Auto ${_as_text(costo.get('auto'), 'N/A')} MXN, "
            f"Moto ${_as_text(costo.get('moto'), 'N/A')} MXN."
        )
        costo_extra = {
            key: value
            for key, value in costo.items()
            if key not in _COSTO_KEYS and not _is_empty(value)
        }
        if costo_extra:
            desc_costo += " Datos adicionales: " + _render_field(costo_extra)
        if "moneda" in costo and not _is_empty(costo.get("moneda")):
            desc_costo += f" Moneda: {_as_text(costo.get('moneda'))}."
    elif not _is_empty(costo_raw):
        desc_costo = f"Costo de {nombre}: {_render_field(costo_raw)}"
    else:
        desc_costo = f"Costo de {nombre}: no especificado."

    # --- contacto ---
    if contacto:
        desc_contacto = (
            f"Contacto {nombre}: Tel {_as_text(contacto.get('telefono'), 'N/A')} / "
            f"{_as_text(contacto.get('telefono_alternativo'), 'N/A')}, "
            f"Email {_as_text(contacto.get('email'), 'N/A')}, "
            f"Horario {_as_text(contacto.get('horario'), 'N/A')}. "
            f"Portal: {_as_text(contacto.get('portal_ayuda'), 'N/A')}"
        )
        contacto_extra = {
            key: value
            for key, value in contacto.items()
            if key not in _CONTACTO_KEYS and not _is_empty(value)
        }
        if contacto_extra:
            desc_contacto += "\nDatos adicionales:\n" + _render_generic(contacto_extra)
    elif not _is_empty(contacto_raw):
        desc_contacto = f"Contacto {nombre}: {_render_generic(contacto_raw)}"
    else:
        desc_contacto = f"Contacto {nombre}: no especificado."

    # --- requisitos presenciales ---
    if isinstance(presencial_raw, dict):
        req_items = _format_list_items(presencial.get("requisitos"))
        if req_items:
            desc_requisitos = (
                f"Requisitos para {nombre} (presencial):\n" + "\n".join(req_items)
            )
        elif any(not _is_empty(presencial.get(key)) for key in _PRESENCIAL_KEYS):
            desc_requisitos = (
                f"Requisitos para {nombre} (presencial):\n"
                "No se documentaron requisitos específicos."
            )
        else:
            desc_requisitos = (
                f"Requisitos para {nombre} (presencial):\n"
                "No hay requisitos documentados."
            )
        extras_presencial = _build_presencial_extras(presencial)
        observaciones_presencial = _build_presencial_observaciones(presencial)
        extra_blocks = [bloque for bloque in (extras_presencial, observaciones_presencial) if bloque]
        if extra_blocks:
            desc_requisitos += "\n" + "\n".join(extra_blocks)
    elif not _is_empty(presencial_raw):
        desc_requisitos = (
            f"Requisitos para {nombre} (presencial):\n"
            + _render_generic(presencial_raw)
        )
    else:
        desc_requisitos = (
            f"Requisitos para {nombre} (presencial):\n"
            "No hay requisitos documentados."
        )

    # --- pasos presenciales ---
    if isinstance(presencial_raw, dict):
        paso_items = _format_list_items(presencial.get("pasos"))
        if paso_items:
            desc_pasos = (
                f"Pasos para {nombre} (presencial):\n" + "\n".join(paso_items)
            )
        elif not _is_empty(presencial):
            desc_pasos = (
                f"Pasos para {nombre} (presencial):\nNo hay pasos documentados."
            )
        else:
            desc_pasos = (
                f"Pasos para {nombre} (presencial):\nNo hay pasos documentados."
            )
        desc_pasos += f"\n\nTiempo: {_as_text(presencial.get('tiempo_resolucion'), 'N/A')}"
        if presencial.get("disponible") is False:
            desc_pasos += "\nDisponible: No"
    elif not _is_empty(presencial_raw):
        desc_pasos = (
            f"Pasos para {nombre} (presencial):\n"
            + _render_generic(presencial_raw)
        )
    else:
        desc_pasos = (
            f"Pasos para {nombre} (presencial):\nNo hay pasos documentados."
            f"\n\nTiempo: N/A"
        )

    # --- ubicaciones ---
    if isinstance(presencial_raw, dict):
        ubicaciones_raw = presencial.get("ubicaciones")
    elif presencial_raw is not None:
        ubicaciones_raw = presencial_raw
    else:
        ubicaciones_raw = None
    if isinstance(ubicaciones_raw, (list, tuple)):
        ubicaciones = []
        for item in ubicaciones_raw:
            if _is_empty(item):
                continue
            formatted = _format_location(item)
            if formatted:
                ubicaciones.append(formatted)
    elif not _is_empty(ubicaciones_raw):
        ubicacion = _format_location(ubicaciones_raw)
        ubicaciones = [ubicacion] if ubicacion else []
    else:
        ubicaciones = []
    if ubicaciones:
        desc_ubicaciones = (
            f"Ubicaciones para {nombre}:\n" + "\n".join(ubicaciones)
        )
    else:
        desc_ubicaciones = f"Ubicaciones para {nombre}:\nNo hay ubicaciones documentadas."

    # --- modalidades web y app ---
    desc_web = _build_modality_description(nombre, "Web", web_raw)
    desc_app = _build_modality_description(nombre, "App", app_raw)

    # --- casos especiales ---
    desc_casos = _build_casos_especiales(nombre, data.get("casos_especiales"))

    chunks = [
        {"aspecto": "descripcion", "descripcion": descripcion},
        {"aspecto": "costo", "descripcion": desc_costo},
        {"aspecto": "contacto", "descripcion": desc_contacto},
        {"aspecto": "requisitos_presencial", "descripcion": desc_requisitos},
        {"aspecto": "pasos_presencial", "descripcion": desc_pasos},
        {"aspecto": "ubicaciones", "descripcion": desc_ubicaciones},
        {"aspecto": "modalidad_web", "descripcion": desc_web},
        {"aspecto": "modalidad_app", "descripcion": desc_app},
        {"aspecto": "casos_especiales", "descripcion": desc_casos},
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
            parsed = json.loads(file_path.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                logger.warning(
                    f"[TRAMITES] {file_path.name} no tiene un objeto JSON raíz; "
                    "se procesará con renderizado genérico"
                )
                parsed = {"contenido": parsed}
            docs.append(parsed)
        except Exception as exc:
            logger.warning(f"[TRAMITES] Error leyendo {file_path}: {exc}")
    return docs


def load_chunks(tramites_dir: str | Path) -> List[Dict[str, Any]]:
    """Devuelve todos los chunks de todos los trámites con metadatos."""
    chunks: List[Dict[str, Any]] = []
    for data in load_tramite_documents(tramites_dir):
        data_dict = _as_dict(data)
        raw_tid = data_dict.get("tramite_id") or data_dict.get("id")
        tid = _as_text(raw_tid, "tramite")
        tid = TRAMITE_OVERRIDES.get(tid, tid)
        source = f"{tid}.json"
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
        data_dict = _as_dict(data)
        tid = _as_text(data_dict.get("tramite_id"))
        if tid:
            titles[tid] = _as_text(data_dict.get("titulo_tramite"), tid)
    return titles


def iter_chunks(chunks: Iterable[Dict[str, Any]]) -> Iterable[str]:
    for chunk in chunks:
        if not isinstance(chunk, dict):
            yield _as_text(chunk)
            continue
        yield _as_text(chunk.get("descripcion") or chunk.get("text") or "")
