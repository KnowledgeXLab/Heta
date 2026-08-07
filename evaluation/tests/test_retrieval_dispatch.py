from __future__ import annotations

import asyncio
import importlib

import pytest


def test_retrieve_knowledge_dispatches_without_answer_generation(monkeypatch):
    # chat_processor imports the multi-hop mode, whose module reads LLM config
    # eagerly.  Supply an in-memory test config so collection does not require
    # a developer's uncommitted config.yaml.
    from hetadb.utils import load_config

    monkeypatch.setattr(load_config, "_config", {
        "project": {
            "llm": {
                "model": "mock",
                "api_key": "mock",
                "base_url": "http://127.0.0.1:1/v1",
                "timeout": 1,
            },
        },
        "db_param": {"parameter": {}},
    })
    chat_processor = importlib.import_module("hetadb.core.chat_processor")
    calls = []

    async def naive(**_kwargs):
        calls.append("naive")
        return {"success": True, "query_info": {}, "data": []}

    async def rerank(**_kwargs):
        calls.append("rerank")
        return {"success": True, "query_info": {"retrieval_strategy": "rrf"}, "data": []}

    async def forbidden_answer(**_kwargs):
        raise AssertionError("answer LLM must not run")

    monkeypatch.setattr(chat_processor, "perform_knowledge_query", naive)
    monkeypatch.setattr(chat_processor, "_perform_knowledge_query_rerank", rerank)
    monkeypatch.setattr(chat_processor, "generate_answer_from_content", forbidden_answer)

    naive_result = asyncio.run(chat_processor.retrieve_knowledge("q", query_mode="naive"))
    rerank_result = asyncio.run(chat_processor.retrieve_knowledge("q", query_mode="rerank"))
    assert calls == ["naive", "rerank"]
    assert naive_result["query_info"]["retrieval_strategy"] == "vector_kg"
    assert rerank_result["query_info"]["retrieval_strategy"] == "rrf"
    with pytest.raises(ValueError):
        asyncio.run(chat_processor.retrieve_knowledge("q", query_mode="direct"))
