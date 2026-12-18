"""Pruebas unitarias de extracción determinista para pase de caja."""
from utils.pase_caja_extract import (
    detect_pase_caja_intent,
    extract_pase_caja_data,
    is_pase_caja_informational,
    mask_3tc,
    mask_placa,
    mask_text_pii,
    normalize_3tc,
    normalize_placa,
)


def test_detect_intent_and_extract_one_shot():
    query = "Genera mi pase de caja para placas ULM738G, 3tc 099"
    assert detect_pase_caja_intent(query) is True
    data = extract_pase_caja_data(query)
    assert data.has_noun is True
    assert data.has_action is True
    assert data.placas == "ULM738G"
    assert data.tres_tc == "099"
    assert data.ambiguous_placas is False


def test_detect_informational_does_not_trigger_generation():
    for query in (
        "¿Qué es un pase de caja y cuánto cuesta?",
        "¿Dónde puedo pagar mi pase de caja?",
        "¿Cómo generar un pase de caja?",
        "¿Cuánto cuesta generar un pase de caja?",
    ):
        assert detect_pase_caja_intent(query) is False
        assert is_pase_caja_informational(query) is True
        assert extract_pase_caja_data(query).is_informational is True


def test_extract_plate_with_dashes():
    data = extract_pase_caja_data("Sácame el pase de caja de placas ABC-123-A")
    assert data.placas == "ABC123A"


def test_extract_3tc_variants():
    assert extract_pase_caja_data("mi 3tc es 0 9 9").tres_tc == "099"
    assert extract_pase_caja_data("la tarjeta termina en 456").tres_tc == "456"
    assert extract_pase_caja_data("últimos 3 dígitos: 123").tres_tc == "123"
    assert extract_pase_caja_data("099", expect_3tc=True).tres_tc == "099"


def test_pending_exact_3tc_does_not_confuse_plate_or_year():
    assert extract_pase_caja_data("2025", expect_3tc=True).tres_tc is None
    assert extract_pase_caja_data("de la placa ABC123 es 099", expect_3tc=True).tres_tc == "099"
    assert extract_pase_caja_data("3tc de mi placa ABC123").tres_tc is None
    assert extract_pase_caja_data("ABC123 con 3tc 099").tres_tc == "099"


def test_false_plate_candidates_are_rejected():
    assert extract_pase_caja_data("vivo en calle123").placas is None
    assert extract_pase_caja_data("2024-ABC1").placas is None


def test_normalizers_and_masks():
    assert normalize_placa("ulm-738-g") == "ULM738G"
    assert normalize_placa("2025") is None
    assert normalize_3tc("0 9 9") == "099"
    assert normalize_3tc("12") is None
    assert mask_placa("ULM738G") == "ULM***"
    assert mask_3tc("099") == "**9"
    assert mask_3tc("099") != "099"
    assert "ABC***" in mask_text_pii("placas ABC123")
    assert "**9" in mask_text_pii("3tc 099")


def test_ambiguous_two_plates_returns_none_with_candidates():
    data = extract_pase_caja_data("Genera pase de caja para las placas ABC123 y XYZ789")
    assert data.ambiguous_placas is True
    assert data.placas is None
    assert set(data.candidate_placas) == {"ABC123", "XYZ789"}


def test_control_words():
    assert extract_pase_caja_data("cancelar").is_cancel is True
    assert extract_pase_caja_data("quiero cancelar").is_cancel is True
    assert extract_pase_caja_data("sí").is_affirmative is True
    assert extract_pase_caja_data("mejor no").is_negative is True
