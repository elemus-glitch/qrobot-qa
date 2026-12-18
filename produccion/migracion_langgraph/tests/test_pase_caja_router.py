"""Pruebas de detección/ruteo de pase de caja en router_node."""
import asyncio

from config.settings import settings
from nodes.router_node import (
    get_unified_schema,
    route_after_unified_analyzer,
    unified_analyzer_node,
)


def test_schema_has_pase_caja_label_and_entities():
    schema = get_unified_schema()
    labels = schema["classifications"][0]["labels"]
    assert "pase_caja" in labels
    assert "tres_tc" in schema["entities"]
    assert "requiere_factura" not in schema["entities"]


def test_route_pase_caja():
    assert route_after_unified_analyzer({"intent": "pase_caja"}) == "pase_caja"


def test_direct_pase_caja_request_skips_gliner_and_extracts_fields(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    out = asyncio.run(unified_analyzer_node({
        "query_original": "Genera mi pase de caja para placas ULM738G, 3tc 099",
        "messages": [],
    }))
    assert out["intent"] == "pase_caja"
    assert out["pase_caja_status"] == "collecting"
    assert out["pase_caja_placas"] == "ULM738G"
    assert out["pase_caja_tres_tc"] == "099"
    assert out["pase_caja_confirmed"] is False


def test_pending_collecting_accepts_3tc_only(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    out = asyncio.run(unified_analyzer_node({
        "query_original": "099",
        "messages": [],
        "pase_caja_status": "collecting",
        "pase_caja_placas": "ULM738G",
        "pase_caja_tres_tc": None,
        "pase_caja_last_question": "3tc",
    }))
    assert out["intent"] == "pase_caja"
    assert out["pase_caja_status"] == "collecting"
    assert out["pase_caja_tres_tc"] == "099"


def test_pending_confirming_accepts_yes_and_records_confirmation(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    out = asyncio.run(unified_analyzer_node({
        "query_original": "sí",
        "messages": [],
        "pase_caja_status": "confirming",
        "pase_caja_placas": "ULM738G",
        "pase_caja_tres_tc": "099",
    }))
    assert out["intent"] == "pase_caja"
    assert out["pase_caja_status"] == "processing"
    assert out["pase_caja_confirmed"] is True


def test_pending_confirming_cancel(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    out = asyncio.run(unified_analyzer_node({
        "query_original": "cancelar",
        "messages": [],
        "pase_caja_status": "confirming",
        "pase_caja_placas": "ULM738G",
        "pase_caja_tres_tc": "099",
    }))
    assert out["intent"] == "pase_caja"
    assert out["pase_caja_status"] == "cancelled"


def test_pending_confirming_ignores_factura_and_reconfirms(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    out = asyncio.run(unified_analyzer_node({
        "query_original": "con factura",
        "messages": [],
        "pase_caja_status": "confirming",
        "pase_caja_placas": "ULM738G",
        "pase_caja_tres_tc": "099",
    }))
    assert out["intent"] == "pase_caja"
    assert out["pase_caja_status"] == "confirming"
    assert out["pase_caja_confirmed"] is False
    assert "pase_caja_requiere_factura" not in out


def test_confirming_with_data_change_reconfirms_instead_of_processing(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    base = {
        "messages": [],
        "pase_caja_status": "confirming",
        "pase_caja_placas": "ULM738G",
        "pase_caja_tres_tc": "099",
    }
    out = asyncio.run(unified_analyzer_node({
        **base,
        "query_original": "sí, pero para placas ABC123",
    }))
    assert out["pase_caja_status"] == "confirming"
    assert out["pase_caja_confirmed"] is False
    assert out["pase_caja_placas"] == "ABC123"

    out2 = asyncio.run(unified_analyzer_node({
        **base,
        "query_original": "con factura",
    }))
    assert out2["pase_caja_status"] == "confirming"
    assert out2["pase_caja_confirmed"] is False

    out3 = asyncio.run(unified_analyzer_node({
        **base,
        "query_original": "quiero cancelar",
    }))
    assert out3["pase_caja_status"] == "cancelled"
