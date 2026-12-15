"""Prueba rápida de retrieval y pipeline RAG usando el backend configurado.

Uso:
    python scripts/check_rag.py "requisitos para dar de baja un vehículo"
    RAG_BACKEND=oci_vector_store OCI_VECTOR_STORE_ENABLED=true \
      OCI_VECTOR_STORE_ID=... python scripts/check_rag.py "cuanto cuesta la tenencia"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import settings  # noqa: E402
from langgraph_core import get_application_stateless  # noqa: E402


async def run(query: str, no_generator: bool) -> None:
    state = {
        "user_id": "check_rag",
        "query_original": query,
        "messages": [],
        "qdrant_contexts": [],
        "llm_prompt": "",
        "response_final": "",
        "tokens_generados": 0,
    }
    if no_generator:
        from nodes.router_node import unified_analyzer_node
        from nodes.qdrant_context_retrieval_node import qdrant_context_retrieval_node
        from nodes.context_builder_node import context_builder_node

        state.update(await unified_analyzer_node(state))
        state.update(await qdrant_context_retrieval_node(state))
        state.update(await context_builder_node(state))
    else:
        app = get_application_stateless()
        state = await app.ainvoke(state)

    print(json.dumps({
        "query": query,
        "rag_backend": settings.RAG_BACKEND,
        "intent": state.get("intent"),
        "target_json": state.get("target_json"),
        "confidence": state.get("confidence"),
        "retrieval_scenario": state.get("retrieval_scenario"),
        "num_contexts": len(state.get("qdrant_contexts", [])),
        "retrieval_metadata": state.get("qdrant_metadata"),
        "prompt_metadata": state.get("prompt_metadata"),
        "response": (state.get("response_final") or "")[:500],
        "error": state.get("error"),
    }, ensure_ascii=False, indent=2, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="cuanto cuesta dar de baja un vehiculo")
    parser.add_argument("--no-generator", action="store_true", help="Solo router + retrieval + prompt")
    args = parser.parse_args()
    asyncio.run(run(args.query, args.no_generator))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
