"""Pruebas del nodo pase_caja_node con cliente HTTP simulado."""
import asyncio
import importlib
import logging

from config.settings import settings
from integrations.pase_caja_client import PaseCajaError, PaseCajaResult
from nodes.pase_caja_node import clear_idempotency_cache, pase_caja_node

pase_caja_node_module = importlib.import_module("nodes.pase_caja_node")


def _base_state(**overrides):
    state = {
        "user_id": "user-test",
        "query_original": "Quiero generar mi pase de caja",
        "messages": [],
        "pase_caja_status": "collecting",
        "pase_caja_placas": None,
        "pase_caja_tres_tc": None,
        "pase_caja_id_usuario": "STI-CHAT-BOT-WS",
        "pase_caja_confirmed": False,
    }
    state.update(overrides)
    return state


def _configure(monkeypatch, enabled=True):
    monkeypatch.setattr(settings, "PASE_CAJA_ENABLED", enabled)
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    monkeypatch.setattr(settings, "APPQRO_PASE_IDEMPOTENCY_TTL", 300)


class _FakeClient:
    calls = []
    mode = "ok"

    def __init__(self):
        pass

    async def generar_pase(self, **kwargs):
        _FakeClient.calls.append(kwargs)
        if _FakeClient.mode == "error":
            raise PaseCajaError("fallo de negocio", code="business_error", latency_ms=50)
        return PaseCajaResult(
            url="https://pagos.ejemplo.gob.mx/pase/abc123",
            latency_ms=123,
            api_codigo=1,
        )


def test_missing_plate_asks_for_plate_without_api_call(monkeypatch):
    _configure(monkeypatch)
    _FakeClient.calls = []
    out = asyncio.run(pase_caja_node(_base_state()))
    assert out["pase_caja_status"] == "collecting"
    assert "placas" in out["response_final"].lower()
    assert _FakeClient.calls == []
    assert out["messages"][-1]["role"] == "assistant"


def test_missing_3tc_asks_for_3tc_without_api_call(monkeypatch):
    _configure(monkeypatch)
    _FakeClient.calls = []
    out = asyncio.run(pase_caja_node(_base_state(pase_caja_placas="ULM738G")))
    assert out["pase_caja_status"] == "collecting"
    assert "3tc" in out["response_final"].lower()
    assert "ULM***" in out["response_final"]
    assert _FakeClient.calls == []


def test_complete_data_asks_confirmation_without_api_call(monkeypatch):
    _configure(monkeypatch)
    _FakeClient.calls = []
    out = asyncio.run(pase_caja_node(_base_state(
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
    )))
    assert out["pase_caja_status"] == "confirming"
    assert "confirmas" in out["response_final"].lower()
    assert "**9" in out["response_final"]
    assert "099" not in out["response_final"]
    assert "factura" not in out["response_final"].lower()
    assert "ULM***" in out["response_final"]
    assert _FakeClient.calls == []


def test_confirmed_flag_without_processing_status_does_not_call_api(monkeypatch):
    _configure(monkeypatch)
    _FakeClient.calls = []
    monkeypatch.setattr(pase_caja_node_module, "PaseCajaClient", _FakeClient)
    out = asyncio.run(pase_caja_node(_base_state(
        pase_caja_status="collecting",
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
        pase_caja_confirmed=True,
    )))
    assert out["pase_caja_status"] == "confirming"
    assert _FakeClient.calls == []


def test_confirmed_success_returns_url_and_clears_pii(monkeypatch, caplog):
    _configure(monkeypatch)
    clear_idempotency_cache()
    _FakeClient.calls = []
    _FakeClient.mode = "ok"
    monkeypatch.setattr(pase_caja_node_module, "PaseCajaClient", _FakeClient)
    state = _base_state(
        pase_caja_status="processing",
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
        pase_caja_confirmed=True,
    )
    with caplog.at_level(logging.INFO):
        out = asyncio.run(pase_caja_node(state))
    assert out["pase_caja_status"] == "completed"
    assert "https://pagos.ejemplo.gob.mx/pase/abc123" in out["response_final"]
    assert out["pase_caja_url"] == "https://pagos.ejemplo.gob.mx/pase/abc123"
    assert out["pase_caja_tres_tc"] is None
    assert out["pase_caja_placas"] is None
    assert len(_FakeClient.calls) == 1
    assert "099" not in caplog.text
    # La URL personal no se guarda en el historial de mensajes.
    assert "https://pagos.ejemplo.gob.mx" not in str(out["messages"])
    # Segunda llamada idéntica usa idempotencia y no repite API.
    out2 = asyncio.run(pase_caja_node(state))
    assert out2["pase_caja_status"] == "completed"
    assert len(_FakeClient.calls) == 1


def test_api_error_returns_safe_message_and_clears_pii(monkeypatch):
    _configure(monkeypatch)
    clear_idempotency_cache()
    _FakeClient.calls = []
    _FakeClient.mode = "error"
    monkeypatch.setattr(pase_caja_node_module, "PaseCajaClient", _FakeClient)
    state = _base_state(
        pase_caja_status="processing",
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
        pase_caja_confirmed=True,
    )
    out = asyncio.run(pase_caja_node(state))
    assert out["pase_caja_status"] == "failed"
    assert out["pase_caja_url"] is None
    assert "fallo de negocio" not in out["response_final"]
    assert out["pase_caja_tres_tc"] is None
    assert out["pase_caja_placas"] is None


def test_cancel_clears_fields_without_api_call(monkeypatch):
    _configure(monkeypatch)
    _FakeClient.calls = []
    state = _base_state(
        pase_caja_status="cancelled",
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
    )
    out = asyncio.run(pase_caja_node(state))
    assert out["pase_caja_status"] == "cancelled"
    assert "cancel" in out["response_final"].lower()
    assert out["pase_caja_placas"] is None
    assert out["pase_caja_tres_tc"] is None
    assert _FakeClient.calls == []


def test_disabled_feature_fails_closed_without_api_call(monkeypatch):
    _configure(monkeypatch, enabled=False)
    _FakeClient.calls = []
    state = _base_state(
        pase_caja_placas="ULM738G",
        pase_caja_tres_tc="099",
        pase_caja_confirmed=True,
    )
    out = asyncio.run(pase_caja_node(state))
    assert out["pase_caja_status"] == "failed"
    assert _FakeClient.calls == []
    assert "disponible" in out["response_final"].lower()
