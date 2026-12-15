"""Índice TF-IDF ligero reutilizable para retrieval local, bucket y pruebas."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", str(text or "").lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text).strip()


def tokenize(text: str) -> List[str]:
    return [tok for tok in re.findall(r"[a-z0-9_]+", normalize(text)) if len(tok) >= 2]


def split_text(text: str, max_chars: int = 1200, overlap: int = 200) -> List[str]:
    """Divide texto largo en fragmentos con solapamiento."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: List[str] = []
    start = 0
    step = max(1, max_chars - overlap)
    while start < len(text):
        end = min(len(text), start + max_chars)
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start += step
    return chunks


class DocumentIndex:
    """Índice TF-IDF en memoria sobre contextos con campo descripcion/text."""

    def __init__(self, contexts: Iterable[Dict[str, Any]]):
        self.contexts: List[Dict[str, Any]] = list(contexts)
        self._matrix = None
        self._vectorizer = None
        if not self.contexts:
            return
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer

            texts = [
                " ".join(
                    [
                        str(c.get("nombre_tramite", "")),
                        str(c.get("aspecto", "")),
                        str(c.get("descripcion") or c.get("text") or c.get("content") or ""),
                    ]
                )
                for c in self.contexts
            ]
            self._vectorizer = TfidfVectorizer(
                tokenizer=tokenize,
                token_pattern=None,
                lowercase=False,
                ngram_range=(1, 2),
                sublinear_tf=True,
            )
            self._matrix = self._vectorizer.fit_transform(texts)
        except Exception:
            self._vectorizer = None
            self._matrix = None

    def __len__(self) -> int:
        return len(self.contexts)

    def search(
        self,
        query: str,
        top_k: int = 5,
        allowed_tramites: Optional[set] = None,
        aspect_boost: Optional[set] = None,
    ) -> List[Tuple[Dict[str, Any], float]]:
        if not self.contexts or not query.strip():
            return []

        allowed = allowed_tramites or None
        boosted = aspect_boost or set()
        results: List[Tuple[Dict[str, Any], float]] = []

        if self._vectorizer is not None and self._matrix is not None:
            from sklearn.metrics.pairwise import cosine_similarity

            query_vec = self._vectorizer.transform([query])
            scores = cosine_similarity(query_vec, self._matrix)[0]
            for idx, base_score in enumerate(scores):
                ctx = self.contexts[idx]
                if allowed is not None and ctx.get("tramite_id") not in allowed:
                    continue
                score = float(base_score)
                if ctx.get("aspecto") in boosted:
                    score += 0.15
                results.append((ctx, score))
        else:
            # Fallback léxico simple si sklearn no está disponible
            q_tokens = set(tokenize(query))
            for ctx in self.contexts:
                if allowed is not None and ctx.get("tramite_id") not in allowed:
                    continue
                text = " ".join(
                    [
                        str(ctx.get("nombre_tramite", "")),
                        str(ctx.get("aspecto", "")),
                        str(ctx.get("descripcion") or ctx.get("text") or ""),
                    ]
                )
                c_tokens = set(tokenize(text))
                overlap = len(q_tokens & c_tokens)
                score = overlap / max(1, len(q_tokens)) + (0.15 if ctx.get("aspecto") in boosted else 0.0)
                results.append((ctx, float(score)))

        results.sort(key=lambda item: item[1], reverse=True)
        return results[:top_k]
