"""Pruebas unitarias del RAG local y normalización de resultados OCI."""
import asyncio
import json
from pathlib import Path

from config.settings import settings
from nodes.context_builder_node import context_builder_node
from nodes.qdrant_context_retrieval_node import qdrant_context_retrieval_node
from nodes.retrieval_local_tramites import retrieve_local_tramites
from nodes.retrieval_oci_object_storage import _parse_object_to_contexts
from nodes.retrieval_oci_vector_store import _normalize_oci_item
from nodes.router_node import enhance_with_keywords, map_entities_to_tramites
from rag.tramites import generate_chunks, get_tramite_titles, load_chunks

TRAMITES_DIR = Path(settings.TRAMITES_DIR)


def test_tramites_and_chunks_present():
    assert TRAMITES_DIR.is_dir()
    chunks = load_chunks(TRAMITES_DIR)
    assert len(chunks) >= 18 * 9
    assert all(c["descripcion"] for c in chunks)


def test_local_retrieval_directo():
    state = {
        "query_original": "cuanto cuesta dar de baja un vehiculo",
        "target_json": "veh-baja.json",
        "confidence": 0.75,
        "ambiguous": False,
        "aspectos_interes": ["costo"],
        "candidate_tramites": [],
    }
    result = retrieve_local_tramites(state)
    assert result["retrieval_scenario"] == "escenario_1_directo"
    contexts = result["qdrant_contexts"]
    assert contexts
    assert all(c["tramite_id"] == "veh-baja" for c in contexts)
    assert any("Costo" in c["descripcion"] or "Baja" in c["descripcion"] for c in contexts)


def test_local_retrieval_global():
    state = {
        "query_original": "que tramites vehiculares existen",
        "target_json": None,
        "confidence": 0.0,
        "ambiguous": False,
        "aspectos_interes": [],
        "candidate_tramites": [],
    }
    result = retrieve_local_tramites(state)
    assert result["retrieval_scenario"] == "escenario_3_global"
    assert len(result["qdrant_contexts"]) > 0


def test_router_keyword_mapping():
    entities = enhance_with_keywords({}, "quiero dar de baja mi vehiculo")
    mapping = map_entities_to_tramites(entities, "quiero dar de baja mi vehiculo")
    assert mapping["top_tramite"] == "veh-baja.json"


def test_context_builder_with_local_context():
    state = {
        "query_original": "cuanto cuesta dar de baja un vehiculo",
        "qdrant_contexts": retrieve_local_tramites({
            "query_original": "cuanto cuesta dar de baja un vehiculo",
            "target_json": "veh-baja.json",
            "confidence": 0.75,
            "ambiguous": False,
            "aspectos_interes": ["costo"],
        })["qdrant_contexts"],
        "retrieval_scenario": "escenario_1_directo",
        "messages": [],
        "api_results": None,
        "intent": "tramite",
    }
    out = asyncio.run(context_builder_node(state))
    assert out["llm_prompt"]
    assert "INFORMACIÓN OFICIAL" in out["llm_prompt"]
    assert out["prompt_metadata"]["sources_used"] == ["qdrant_direct"]


def test_dispatcher_falls_back_to_local(monkeypatch):
    monkeypatch.setattr(settings, "RAG_BACKEND", "oci_vector_store")
    monkeypatch.setattr(settings, "OCI_VECTOR_STORE_ENABLED", True)
    monkeypatch.setattr(settings, "OCI_VECTOR_STORE_ID", "vs_test")
    monkeypatch.setattr(settings, "RAG_FALLBACK_LOCAL", True)

    def boom(state):
        raise RuntimeError("OCI no disponible en prueba")

    monkeypatch.setattr("nodes.retrieval_oci_vector_store.retrieve_oci_vector_store", boom)
    state = {
        "query_original": "cuanto cuesta dar de baja un vehiculo",
        "target_json": "veh-baja.json",
        "confidence": 0.75,
        "ambiguous": False,
        "aspectos_interes": ["costo"],
        "candidate_tramites": [],
    }
    result = asyncio.run(qdrant_context_retrieval_node(state))
    assert result["qdrant_contexts"]
    meta = result["qdrant_metadata"]
    assert meta["fallback_from"] == "oci_vector_store"
    assert meta["backend_used"] == "local"


def test_normalize_oci_vector_store_item():
    titles = get_tramite_titles(TRAMITES_DIR)
    item = {
        "file_id": "file_123",
        "filename": "veh-baja.md",
        "score": 0.87,
        "attributes": {"tramite_id": "veh-baja", "aspecto": "costo"},
        "content": [{"type": "text", "text": "Costo de baja: $0 MXN"}],
    }
    ctx = _normalize_oci_item(item, titles)
    assert ctx is not None
    assert ctx["tramite_id"] == "veh-baja"
    assert ctx["nombre_tramite"] in titles.values()
    assert ctx["aspecto"] == "costo"
    assert ctx["descripcion"] == "Costo de baja: $0 MXN"
    assert ctx["score"] == 0.87
    assert ctx["backend"] == "oci_vector_store"


def test_normalize_oci_vector_store_header_chunk_without_local_files():
    item = {
        "file_id": "file-phx-123",
        "filename": "tramites/veh-alta-nuevo.md",
        "score": 0.93,
        "attributes": {},
        "content": [{
            "type": "text",
            "text": (
                "tramites/veh-alta-nuevo.md: Alta de Vehículo Nuevo en el "
                "Padrón Vehicular Estatal: requisitos_presencial\n\n"
                "Requisitos para Alta de Vehículo Nuevo (presencial):\n- Factura"
            ),
        }],
    }
    ctx = _normalize_oci_item(item, {})
    assert ctx is not None
    assert ctx["tramite_id"] == "veh-alta-nuevo"
    assert ctx["nombre_tramite"] == "Alta de Vehículo Nuevo en el Padrón Vehicular Estatal"
    assert ctx["aspecto"] == "requisitos_presencial"
    assert ctx["descripcion"].startswith("Requisitos para Alta de Vehículo Nuevo")
    assert "tramites/veh-alta-nuevo.md:" not in ctx["descripcion"]


def test_parse_canonical_json_from_bucket():
    titles = get_tramite_titles(TRAMITES_DIR)
    raw = (TRAMITES_DIR / "veh-baja.json").read_bytes()
    contexts = _parse_object_to_contexts("veh-baja.json", raw, titles)
    assert len(contexts) == len(generate_chunks(json.loads(raw)))
    assert {c["tramite_id"] for c in contexts} == {"veh-baja"}


def test_parse_markdown_from_bucket():
    titles = get_tramite_titles(TRAMITES_DIR)
    raw = "# Manual de prueba\n\nLa tenencia se paga cada año.".encode()
    contexts = _parse_object_to_contexts("manual-tenencia.md", raw, titles)
    assert len(contexts) >= 1
    assert "tenencia" in contexts[0]["descripcion"].lower()
    assert contexts[0]["backend"] == "oci_object_storage"
