"""Genera documentos listos para subir al bucket de OCI desde los trámites canónicos.

Uso:
    python scripts/prepare_oci_rag_documents.py
    python scripts/prepare_oci_rag_documents.py --output-dir /tmp/oci_rag_docs
    python scripts/prepare_oci_rag_documents.py --upload

Por defecto escribe un Markdown por trámite en ``produccion/oci_rag_documents/``.
Con ``--upload`` además los sube al bucket configurado en ``.env`` usando
Instance Principal (requiere permisos de Object Storage).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import settings  # noqa: E402
from rag.tramites import load_tramite_documents, generate_chunks  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def _safe_text(value, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str) or default
    text = str(value).strip()
    return text if text else default


def _safe_filename(value: str) -> str:
    safe = value.replace("/", "_").replace("\\", "_").strip()
    if not safe or safe in {".", ".."}:
        return "tramite"
    return safe


def build_markdown(data: dict) -> str:
    data_dict = data if isinstance(data, dict) else {"contenido": data}
    titulo = _safe_text(
        data_dict.get("titulo_tramite")
        or data_dict.get("tramite_id")
        or data_dict.get("id"),
        "Trámite",
    )
    lines = [f"# {titulo}", ""]
    for chunk in generate_chunks(data_dict):
        lines.append(f"## {chunk.get('aspecto', 'detalle')}")
        lines.append("")
        lines.append(_safe_text(chunk.get("descripcion")))
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def generate_documents(tramites_dir: Path, output_dir: Path) -> list[dict]:
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    used_filenames: set[str] = set()
    for data in load_tramite_documents(tramites_dir):
        data_dict = data if isinstance(data, dict) else {"contenido": data}
        tid = _safe_text(data_dict.get("tramite_id") or data_dict.get("id"), "tramite")
        base_filename = _safe_filename(tid)
        filename = f"{base_filename}.md"
        suffix = 2
        while filename in used_filenames:
            filename = f"{base_filename}-{suffix}.md"
            suffix += 1
        used_filenames.add(filename)
        path = output_dir / filename
        path.write_text(build_markdown(data_dict), encoding="utf-8")
        chunks = generate_chunks(data_dict)
        manifest.append({
            "file": filename,
            "tramite_id": tid,
            "titulo_tramite": data_dict.get("titulo_tramite"),
            "chunks": [
                {
                    "aspecto": c.get("aspecto", "detalle"),
                    "descripcion": c.get("descripcion", ""),
                }
                for c in chunks
            ],
        })
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def upload_to_bucket(output_dir: Path, namespace: str, bucket: str, prefix: str = "") -> int:
    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.object_storage.ObjectStorageClient(
        {"region": settings.OCI_OBJECT_STORAGE_REGION},
        signer=signer,
    )
    prefix = prefix.strip("/")
    uploaded = 0
    for path in sorted(output_dir.glob("*.md")):
        object_name = f"{prefix}/{path.name}" if prefix else path.name
        with path.open("rb") as fh:
            client.put_object(namespace, bucket, object_name, fh)
        uploaded += 1
        logger.info(f"Subido: oci://{bucket}/{object_name}")
    return uploaded


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tramites-dir",
        type=Path,
        default=Path(settings.TRAMITES_DIR),
        help="Directorio con los JSON canónicos (default: settings.TRAMITES_DIR)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "oci_rag_documents",
        help="Directorio de salida para los Markdown",
    )
    parser.add_argument("--upload", action="store_true", help="Subir los documentos al bucket de OCI")
    parser.add_argument("--namespace", default=settings.OCI_OBJECT_STORAGE_NAMESPACE)
    parser.add_argument("--bucket", default=settings.OCI_OBJECT_STORAGE_BUCKET)
    parser.add_argument("--prefix", default=settings.OCI_OBJECT_STORAGE_PREFIX)
    args = parser.parse_args()

    manifest = generate_documents(args.tramites_dir, args.output_dir)
    logger.info(f"Generados {len(manifest)} documentos en {args.output_dir}")

    if args.upload:
        if not args.namespace or not args.bucket:
            logger.error("Para --upload configura OCI_OBJECT_STORAGE_NAMESPACE y OCI_OBJECT_STORAGE_BUCKET")
            return 2
        count = upload_to_bucket(args.output_dir, args.namespace, args.bucket, args.prefix or "")
        logger.info(f"Subidos {count} documentos a {args.bucket}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
