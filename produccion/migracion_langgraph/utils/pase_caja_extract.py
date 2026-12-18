"""Extracción determinista de datos para el flujo de pase de caja."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlparse


def normalize_text(text: str) -> str:
    """Minúsculas, sin acentos y con espacios colapsados."""
    raw = unicodedata.normalize("NFD", str(text or ""))
    raw = "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", raw).strip().lower()


def normalize_placa(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    value = re.sub(r"[^A-Za-z0-9]", "", str(raw)).upper()
    if not value or len(value) < 5 or len(value) > 8:
        return None
    if value.isdigit():
        return None
    if re.fullmatch(r"(?:19|20)\d{2}", value):
        return None
    if value.startswith("3TC"):
        return None
    if re.match(r"^\d{4}", value):
        return None
    return value


def normalize_3tc(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    value = re.sub(r"[^A-Za-z0-9]", "", str(raw)).upper()
    if len(value) != 3:
        return None
    if not value.isdigit():
        return None
    return value


PASE_CAJA_NOUN_RE = re.compile(
    r"\b(?:pase\s+de\s+caja|pase\s+caja|pase\s+para\s+caja)\b",
    re.IGNORECASE,
)
PASE_CAJA_ACTION_RE = re.compile(
    r"\b(?:generar|genera|generame|sacar|saca|sacame|obtener|obten|obtenme|"
    r"hacer|haz|hazme|solicitar|solicita|solicitame|necesito|quiero|dame|"
    r"emitir|emite|crear|crea|pagar|pago)\b",
    re.IGNORECASE,
)
PASE_CAJA_EXPLICIT_ACTION_RE = re.compile(
    r"\b(?:generar|genera|generame|sacar|saca|sacame|obtener|obten|obtenme|"
    r"emitir|emite|crear|crea|haz|hazme|dame)\b",
    re.IGNORECASE,
)
PASE_CAJA_INFO_RE = re.compile(
    r"\b(?:que\s+es|que\s+significa|para\s+que\s+sirve|requisitos|"
    r"cuanto\s+cuesta|costo|precio|donde|como|puedo\s+pagar|"
    r"se\s+paga|funciona|informacion|sirve)\b",
    re.IGNORECASE,
)

PLACA_QRO_RE = re.compile(
    r"\b[A-Z]{3}[- ]?\d{2,3}(?:-[A-Z0-9]{1,2}|[A-Z]{1,2})?\b",
    re.IGNORECASE,
)
PLACA_GENERICA_RE = re.compile(
    r"\b(?=[A-Z0-9-]*[A-Z])(?=[A-Z0-9-]*\d)[A-Z0-9]{3}-?[A-Z0-9]{3}\b",
    re.IGNORECASE,
)
PLACA_CONTEXT_RE = re.compile(
    r"\b(?:placa|placas|matricula|auto|carro|vehiculo|moto|camioneta)\b",
    re.IGNORECASE,
)

RE_3TC_KEYWORD = re.compile(
    r"(?:"
    r"\b3\s*tc\b"
    r"|(?:ultimos?|ultimas?)\s+(?:3|tres)\s+(?:digitos?|caracteres?|numeros?)"
    r"|termina(?:cion)?\s+en"
    r"|terminacion"
    r")"
    r"[^0-9]{0,25}"
    r"(\d(?:[\s\-]?\d){2})\b",
    re.IGNORECASE,
)
RE_3TC_EXACTO = re.compile(r"^\s*(\d(?:[\s\-]?\d){2})\s*$")
RE_SOLO_TRES_DIGITOS = re.compile(r"\b(\d{3})\b")

AFFIRMATIVE_RE = re.compile(
    r"^\s*(?:si|confirmo|confirmar|dale|ok|okay|de acuerdo|correcto|adelante|yes)\b",
    re.IGNORECASE,
)
NEGATIVE_RE = re.compile(
    r"^\s*(?:no|nop|mejor no|cancelar|cancela|cancelalo|olvidalo|salir)\b",
    re.IGNORECASE,
)
CANCEL_RE = re.compile(
    r"\b(?:cancelar|cancela|cancelalo|olvidalo|mejor\s+no|salir)\b",
    re.IGNORECASE,
)


@dataclass
class PaseCajaExtraction:
    placas: Optional[str] = None
    tres_tc: Optional[str] = None
    has_noun: bool = False
    has_action: bool = False
    is_informational: bool = False
    is_cancel: bool = False
    is_affirmative: bool = False
    is_negative: bool = False
    candidate_placas: List[str] = field(default_factory=list)
    ambiguous_placas: bool = False


def _extract_plates(query: str) -> tuple[Optional[str], List[str], bool]:
    raw = str(query or "")
    if not raw.strip():
        return None, [], False
    raw_matches = []
    seen_spans = set()
    for pattern in (PLACA_QRO_RE, PLACA_GENERICA_RE):
        for match in pattern.finditer(raw):
            span = (match.start(), match.end())
            if span in seen_spans:
                continue
            seen_spans.add(span)
            value = normalize_placa(match.group(0))
            if not value:
                continue
            if value == "3TC" or value.startswith("3TC"):
                continue
            if re.fullmatch(r"(?:19|20)\d{2}", value):
                continue
            raw_matches.append((match.start(), match.end(), value))

    if not raw_matches:
        return None, [], False

    # Preferir coincidencias más largas y descartar subcoincidencias traslapadas
    # (p. ej. ABC123 dentro de ABC-123-A).
    accepted = []
    for start, end, value in sorted(raw_matches, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(not (end <= a_start or start >= a_end) for a_start, a_end, _ in accepted):
            continue
        accepted.append((start, end, value))
    accepted.sort(key=lambda item: item[0])

    ordered = []
    for start, end, value in accepted:
        if value not in ordered:
            ordered.append(value)

    if len(ordered) == 1:
        return ordered[0], ordered, False

    # Si hay varias, preferir las que estén cerca de palabras de contexto.
    context_scores = {}
    for start, end, value in accepted:
        window = raw[max(0, start - 50): end + 50]
        if PLACA_CONTEXT_RE.search(window):
            context_scores[value] = context_scores.get(value, 0) + 1
    if context_scores:
        best_score = max(context_scores.values())
        best = [value for value in ordered if context_scores.get(value, 0) == best_score]
        if len(best) == 1:
            return best[0], ordered, False

    return None, ordered, True


def _extract_3tc(query: str, *, expect_3tc: bool = False) -> Optional[str]:
    norm = normalize_text(query)
    for keyword_match in RE_3TC_KEYWORD.finditer(norm):
        group_start = keyword_match.start(1)
        # Evitar tomar los últimos dígitos de una placa (p. ej. ABC123).
        if group_start > 0 and norm[group_start - 1].isalpha():
            continue
        value = normalize_3tc(keyword_match.group(1))
        if value:
            return value

    exact_match = RE_3TC_EXACTO.match(norm)
    if exact_match:
        value = normalize_3tc(exact_match.group(1))
        if value:
            return value

    if expect_3tc and len(norm) <= 40:
        # Quitar placas para no confundir sus dígitos con el 3tc.
        cleaned = norm
        for pattern in (PLACA_QRO_RE, PLACA_GENERICA_RE):
            cleaned = pattern.sub(" ", cleaned)
        tokens = RE_SOLO_TRES_DIGITOS.findall(cleaned)
        if len(tokens) == 1:
            return normalize_3tc(tokens[0])
    return None


def _is_informational_raw(raw: str, norm: str, placas: Optional[str], tres_tc: Optional[str]) -> bool:
    if not PASE_CAJA_NOUN_RE.search(norm):
        return False
    if placas or tres_tc:
        return False
    is_question = ("?" in raw) or ("¿" in raw)
    if PASE_CAJA_INFO_RE.search(norm) or is_question:
        return True
    return False


def detect_pase_caja_intent(query: str) -> bool:
    norm = normalize_text(query)
    if not PASE_CAJA_NOUN_RE.search(norm):
        return False
    data = extract_pase_caja_data(query)
    if data.is_informational:
        return False
    if data.placas or data.tres_tc:
        return True
    return bool(data.has_action)


def is_pase_caja_informational(query: str) -> bool:
    raw = str(query or "")
    norm = normalize_text(raw)
    placas, _, _ = _extract_plates(raw)
    tres_tc = _extract_3tc(raw)
    return _is_informational_raw(raw, norm, placas, tres_tc)


def extract_pase_caja_data(query: str, *, expect_3tc: bool = False) -> PaseCajaExtraction:
    raw = str(query or "")
    norm = normalize_text(raw)
    placas, candidates, ambiguous = _extract_plates(raw)
    tres_tc = _extract_3tc(raw, expect_3tc=expect_3tc)
    has_noun = bool(PASE_CAJA_NOUN_RE.search(norm))
    has_action = bool(PASE_CAJA_ACTION_RE.search(norm))
    informational = _is_informational_raw(raw, norm, placas, tres_tc)
    is_cancel = bool(CANCEL_RE.search(norm))
    is_affirmative = bool(AFFIRMATIVE_RE.match(norm))
    is_negative = bool(NEGATIVE_RE.match(norm))
    return PaseCajaExtraction(
        placas=placas,
        tres_tc=tres_tc,
        has_noun=has_noun,
        has_action=has_action,
        is_informational=informational,
        is_cancel=is_cancel,
        is_affirmative=is_affirmative,
        is_negative=is_negative,
        candidate_placas=candidates,
        ambiguous_placas=ambiguous,
    )


def mask_placa(placa: Optional[str]) -> str:
    value = normalize_placa(placa)
    if not value:
        return "***"
    if len(value) <= 3:
        return value[0] + "**"
    return value[:3] + "***"


def mask_3tc(tres_tc: Optional[str]) -> str:
    value = normalize_3tc(tres_tc)
    if not value:
        return "***"
    return "**" + value[-1]


def mask_text_pii(text: str) -> str:
    """Enmascara placas y valores 3tc en texto para logs/historial."""
    raw = str(text or "")
    if not raw:
        return ""

    def _replace_plate(match: re.Match) -> str:
        value = normalize_placa(match.group(0))
        return mask_placa(value) if value else match.group(0)

    masked = PLACA_QRO_RE.sub(_replace_plate, raw)
    masked = PLACA_GENERICA_RE.sub(_replace_plate, masked)

    def _replace_3tc(match: re.Match) -> str:
        prefix = match.group(1)
        value = normalize_3tc(match.group(2))
        return prefix + (mask_3tc(value) if value else match.group(2))

    masked = re.sub(
        r"((?:\b3\s*tc\b|(?:ultimos?|ultimas?)\s+(?:3|tres)\s+"
        r"(?:digitos?|caracteres?|numeros?)|termina(?:cion)?\s+en|terminacion)"
        r"[^0-9]{0,25})(\d(?:[\s\-]?\d){2})\b",
        _replace_3tc,
        masked,
        flags=re.IGNORECASE,
    )
    return masked


def is_valid_https_url(url: Optional[str]) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    return parsed.scheme == "https" and bool(parsed.netloc)
