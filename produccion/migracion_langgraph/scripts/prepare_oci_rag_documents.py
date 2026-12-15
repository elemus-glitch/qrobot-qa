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


def build_markdown(data: dict) -> str:
    titulo = data.get("titulo_tramite") or data.get("tramite_id") or "Trámite"
    lines = [f"# {titulo}", ""]
    for chunk in generate_chunks(data):
        lines.append(f"## {chunk['aspecto']}")
        lines.append("")
        lines.append(chunk["descripcion"])
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def generate_documents(tramites_dir: Path, output_dir: Path) -> list[dict]:
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for data in load_tramite_documents(tramites_dir):
        tid = data.get("tramite_id") or "tramite"
        filename = f"{tid}.md"
        path = output_dir / filename
        path.write_text(build_markdown(data), encoding="utf-8")
        chunks = generate_chunks(data)
        manifest.append({
            "file": filename,
            "tramite_id": tid,
            "titulo_tramite": data.get("titulo_tramite"),
            "chunks": [
                {"aspecto": c["aspecto"], "descripcion": c["descripcion"]}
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
