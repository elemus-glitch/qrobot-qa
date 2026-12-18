"""Pruebas del cliente HTTP de pase de caja con httpx.MockTransport."""
import asyncio
import json

import httpx
import pytest

from config.settings import settings
from integrations.pase_caja_client import (
    PaseCajaAuthError,
    PaseCajaClient,
    PaseCajaConfigError,
    PaseCajaError,
    PaseCajaTimeoutError,
)


def _configure(monkeypatch):
    monkeypatch.setattr(settings, "APPQRO_PASE_TOKEN_URL", "https://api.test/auth/login")
    monkeypatch.setattr(settings, "APPQRO_GENERAR_PASE_URL", "https://api.test/generarPase")
    monkeypatch.setattr(settings, "APPQRO_PASE_USER", "test-user")
    monkeypatch.setattr(settings, "APPQRO_PASE_PASS", "test-pass")
    monkeypatch.setattr(settings, "APPQRO_ID_USUARIO", "STI-CHAT-BOT-WS")
    monkeypatch.setattr(settings, "APPQRO_PASE_TIMEOUT", 5)
    monkeypatch.setattr(settings, "APPQRO_PASE_CONNECT_TIMEOUT", 1.0)


def test_client_success_login_and_generate(monkeypatch):
    _configure(monkeypatch)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={"codigo": 1, "datos": {"token": "tok123"}})
        body = json.loads(request.content)
        assert request.headers.get("authorization") == "Bearer tok123"
        assert body["placas"] == "ULM738G"
        assert body["3tc"] == "099"
        assert body["requiere_factura"] == "N"
        assert body["id_usuario"] == "STI-CHAT-BOT-WS"
        return httpx.Response(200, json={
            "codigo": 1,
            "datos": {"url": "https://pagos.test/pase/1"},
        })

    client = PaseCajaClient(transport=httpx.MockTransport(handler))
    result = asyncio.run(client.generar_pase("ulm-738-g", "099", correlation_id="corr-1"))
    assert result.url == "https://pagos.test/pase/1"
    assert result.api_codigo == 1
    assert result.latency_ms >= 0
    assert "/auth/login" in "".join(seen.keys())
    assert "/generarPase" in "".join(seen.keys())


def test_client_login_failure_raises_auth_error(monkeypatch):
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"codigo": -1, "mensaje": "Credenciales inválidas"})

    client = PaseCajaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PaseCajaAuthError):
        asyncio.run(client.generar_pase("ULM738G", "099"))  # noqa: ASYNC240


def test_client_business_error_raises_pase_error(monkeypatch):
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={"codigo": 1, "datos": {"token": "tok"}})
        return httpx.Response(200, json={"codigo": -1, "mensaje": "Placa no encontrada"})

    client = PaseCajaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PaseCajaError) as exc_info:
        asyncio.run(client.generar_pase("ULM738G", "099"))
    assert exc_info.value.code == "business_error"


def test_client_invalid_url_raises_error(monkeypatch):
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={"codigo": 1, "datos": {"token": "tok"}})
        return httpx.Response(200, json={"codigo": 1, "datos": {"url": "http://inseguro.test"}})

    client = PaseCajaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PaseCajaError) as exc_info:
        asyncio.run(client.generar_pase("ULM738G", "099"))
    assert exc_info.value.code == "invalid_url"


def test_client_timeout_raises_timeout_error(monkeypatch):
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    client = PaseCajaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PaseCajaTimeoutError):
        asyncio.run(client.generar_pase("ULM738G", "099"))


def test_client_missing_config_fails_closed(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "APPQRO_PASE_PASS", "")
    with pytest.raises(PaseCajaConfigError):
        PaseCajaClient()


def test_client_rejects_non_https_urls(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(settings, "APPQRO_PASE_TOKEN_URL", "http://api.test/auth/login")
    with pytest.raises(PaseCajaConfigError) as exc_info:
        PaseCajaClient()
    assert exc_info.value.code == "config_invalid_url"
