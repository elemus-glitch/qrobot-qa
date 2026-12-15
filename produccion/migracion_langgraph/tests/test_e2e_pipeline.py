"""
Test E2E - Pipeline RAG Completo

Valida el flujo completo:
session_loader -> analyzer -> qdrant -> context_builder -> generator

Ejecutar con:
    /opt/qrobot/conda/opc/envs/asistente-uia/bin/python -m pytest -q tests/test_e2e_pipeline.py
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncio
from langgraph_core import get_application_stateless

import os
import pytest
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_E2E_TESTS") != "1",
    reason="E2E requiere GLiNER2 (:8300) y OCI Phoenix; usar RUN_E2E_TESTS=1 para ejecutar",
)


async def test_e2e_pipeline_escenario_1_directo():
    """
    Test E2E - Escenario 1: Tramite directo identificado
    Query: "cuanto cuesta dar de baja un vehiculo"
    
    Flujo esperado:
    session_loader -> analyzer (tramite) -> qdrant (escenario_1) -> context_builder -> generator
    """
    print("\n" + "=" * 70)
    print("TEST E2E: Escenario 1 - Tramite Directo (veh-baja)")
    print("=" * 70)
    
    app = get_application_stateless()
    
    initial_state = {
        "user_id": "test_e2e_001",
        "query_original": "cuanto cuesta dar de baja un vehiculo"
    }
    
    config = {"configurable": {"thread_id": "test_e2e_001"}}
    
    final_state = await app.ainvoke(initial_state, config=config)
    
    # Validaciones por nodo
    print("\n-- Session Loader:")
    assert "messages" in final_state
    print(f"   OK Messages: {len(final_state.get('messages', []))} mensajes")
    
    print("\n-- Unified Analyzer (GLiNER2):")
    assert "target_json" in final_state
    assert final_state["target_json"] == "veh-baja.json"
    assert final_state.get("intent") == "tramite"
    print(f"   OK Target JSON: {final_state['target_json']}")
    print(f"   OK Intent: {final_state['intent']}")
    print(f"   OK Aspectos: {final_state.get('aspectos_interes', [])}")
    
    print("\n-- Qdrant Retrieval:")
    assert "qdrant_contexts" in final_state
    assert len(final_state["qdrant_contexts"]) > 0
    assert final_state.get("retrieval_scenario") == "escenario_1_directo"
    print(f"   OK Scenario: {final_state['retrieval_scenario']}")
    print(f"   OK Contexts: {len(final_state['qdrant_contexts'])} chunks")
    
    print("\n-- Context Builder:")
    assert "llm_prompt" in final_state
    assert len(final_state["llm_prompt"]) > 0
    assert "prompt_metadata" in final_state
    print(f"   OK Prompt length: {len(final_state['llm_prompt'])} chars")
    print(f"   OK Sources: {final_state['prompt_metadata']['sources_used']}")
    assert "qdrant_direct" in final_state["prompt_metadata"]["sources_used"]
    
    print("\n-- Generator:")
    assert "response_final" in final_state
    assert len(final_state["response_final"]) > 0
    print(f"   OK Response length: {len(final_state['response_final'])} chars")
    print(f"   OK Tokens: {final_state.get('tokens_generados', 0)}")
    
    print(f"\n   RESPUESTA: {final_state['response_final'][:200]}...")
    
    print("\n   >>> TEST 1 PASADO")


async def test_e2e_pipeline_tramite_generico():
    """
    Test E2E - Tramite generico sin target_json especifico
    Query: "que tramites vehiculares existen"
    
    Flujo esperado:
    session_loader -> analyzer (tramite) -> qdrant (escenario_3 global) -> context_builder -> generator
    """
    print("\n" + "=" * 70)
    print("TEST E2E: Escenario 3 - Tramite Generico (sin target)")
    print("=" * 70)
    
    app = get_application_stateless()
    
    initial_state = {
        "user_id": "test_e2e_003",
        "query_original": "que tramites vehiculares existen"
    }
    
    config = {"configurable": {"thread_id": "test_e2e_003"}}
    
    final_state = await app.ainvoke(initial_state, config=config)
    
    print("\n-- Analyzer:")
    print(f"   Intent: {final_state.get('intent')}")
    print(f"   Target: {final_state.get('target_json')}")
    print(f"   Confidence: {final_state.get('confidence', 0):.2f}")
    
    print("\n-- Qdrant:")
    scenario = final_state.get("retrieval_scenario", "N/A")
    print(f"   Scenario: {scenario}")
    contexts = final_state.get("qdrant_contexts", [])
    print(f"   Contexts: {len(contexts)} chunks")
    
    print("\n-- Generator:")
    assert "response_final" in final_state
    assert len(final_state["response_final"]) > 0
    print(f"   OK Response length: {len(final_state['response_final'])} chars")
    print(f"   RESPUESTA: {final_state['response_final'][:200]}...")
    
    print("\n   >>> TEST 2 PASADO")


async def test_e2e_pipeline_otro_tramite():
    """
    Test E2E - Segundo tramite directo para validar consistencia
    Query: "que necesito para sacar placas nuevas"
    """
    print("\n" + "=" * 70)
    print("TEST E2E: Tramite Directo 2 (alta/placas)")
    print("=" * 70)
    
    app = get_application_stateless()
    
    initial_state = {
        "user_id": "test_e2e_004",
        "query_original": "que necesito para sacar placas nuevas"
    }
    
    config = {"configurable": {"thread_id": "test_e2e_004"}}
    
    final_state = await app.ainvoke(initial_state, config=config)
    
    print("\n-- Analyzer:")
    print(f"   Intent: {final_state.get('intent')}")
    print(f"   Target: {final_state.get('target_json')}")
    print(f"   Confidence: {final_state.get('confidence', 0):.2f}")
    print(f"   Aspectos: {final_state.get('aspectos_interes', [])}")
    
    # Debe ser tramite (no trivial/off_topic)
    assert final_state.get("intent") == "tramite"
    
    print("\n-- Qdrant:")
    scenario = final_state.get("retrieval_scenario", "N/A")
    print(f"   Scenario: {scenario}")
    contexts = final_state.get("qdrant_contexts", [])
    print(f"   Contexts: {len(contexts)} chunks")
    
    print("\n-- RAG Pipeline:")
    assert "llm_prompt" in final_state or "response_final" in final_state
    
    print("\n-- Generator:")
    assert "response_final" in final_state
    assert len(final_state["response_final"]) > 0
    print(f"   OK Response length: {len(final_state['response_final'])} chars")
    print(f"   RESPUESTA: {final_state['response_final'][:200]}...")
    
    print("\n   >>> TEST 3 PASADO")


async def run_all_tests():
    """Ejecuta todos los tests E2E en un mismo event loop."""
    
    print("\n" * 2)
    print("=" * 70)
    print("INICIANDO TESTS E2E DEL PIPELINE RAG")
    print("=" * 70)
    
    passed = 0
    failed = 0
    errors = []
    
    tests = [
        ("Escenario 1 - Directo", test_e2e_pipeline_escenario_1_directo),
        ("Escenario 3 - Generico", test_e2e_pipeline_tramite_generico),
        ("Tramite Directo 2", test_e2e_pipeline_otro_tramite),
    ]
    
    for name, test_fn in tests:
        try:
            await test_fn()
            passed += 1
        except Exception as e:
            failed += 1
            errors.append((name, str(e)))
            print(f"\n   >>> TEST FALLIDO: {name}")
            print(f"       Error: {e}")
    
    print("\n" + "=" * 70)
    print(f"RESULTADOS: {passed} pasados, {failed} fallidos de {len(tests)} tests")
    
    if errors:
        print("\nErrores:")
        for name, err in errors:
            print(f"  - {name}: {err}")
    
    print("=" * 70)
    
    return failed == 0


if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    exit(0 if success else 1)
