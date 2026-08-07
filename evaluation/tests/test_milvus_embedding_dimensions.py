from __future__ import annotations

from types import SimpleNamespace

import pytest

from hetadb.core.db_build.graph_db import node_dedup_merge, rel_dedup_merge
from hetadb.core.db_build.vector_db import vector_db


class _FakeCollection:
    def __init__(self, dim: int, *, num_entities: int = 1) -> None:
        self.schema = SimpleNamespace(
            fields=[SimpleNamespace(name="embedding", params={"dim": dim})],
        )
        self.num_entities = num_entities
        self.loaded = False

    def load(self) -> None:
        self.loaded = True


@pytest.mark.parametrize(
    ("ensure_collection", "patch_connect"),
    [
        (vector_db.ensure_nodes_collection, True),
        (vector_db.ensure_rel_collection, False),
    ],
)
def test_existing_collection_dimension_mismatch_is_rejected(
    monkeypatch,
    ensure_collection,
    patch_connect,
):
    collection = _FakeCollection(1024)
    monkeypatch.setattr(vector_db.utility, "has_collection", lambda _name: True)
    monkeypatch.setattr(vector_db, "Collection", lambda _name: collection)
    if patch_connect:
        monkeypatch.setattr(vector_db, "connect_milvus", lambda: None)

    with pytest.raises(ValueError, match=r"1024, expected 2560"):
        ensure_collection("evaluation_collection", dim=2560)

    assert not collection.loaded


@pytest.mark.parametrize(
    ("insert_records", "record_kind"),
    [
        (vector_db.insert_nodes_records_to_milvus, "node"),
        (vector_db.insert_relations_to_milvus, "relation"),
    ],
)
def test_all_invalid_embeddings_fail_instead_of_succeeding(
    insert_records, record_kind,
):
    collection = _FakeCollection(2560)

    with pytest.raises(ValueError, match=rf"All 1 {record_kind} records"):
        insert_records(collection, [{"embedding": [0.0] * 1024}])


def test_final_dedup_uses_configured_embedding_dimension(monkeypatch, tmp_path):
    calls: list[tuple[str, int]] = []
    collection = _FakeCollection(2560)

    monkeypatch.setattr(node_dedup_merge, "connect_milvus", lambda: None)
    monkeypatch.setattr(
        node_dedup_merge,
        "ensure_nodes_collection",
        lambda name, dim: calls.append((name, dim)) or collection,
    )
    monkeypatch.setattr(rel_dedup_merge, "connect_milvus", lambda: None)
    monkeypatch.setattr(
        rel_dedup_merge,
        "ensure_rel_collection",
        lambda name, dim: calls.append((name, dim)) or collection,
    )

    common = {
        "input_data_dir": str(tmp_path / "input"),
        "output_data_dir": str(tmp_path / "output"),
        "use_llm": None,
        "dataset": "heta_eval_sample__corpus",
        "emb_cfg": {},
        "embedding_dim": 2560,
        "top_k": 10,
        "batch_size": 100,
        "max_workers": 1,
        "temperature": 0.1,
        "llm_max_retries": 1,
        "sync_pg": False,
    }
    node_dedup_merge.run_milvus_dedup(
        merge_cluster_prompt="",
        **common,
    )
    rel_dedup_merge.run_rel_milvus_dedup(
        merge_rel_prompt="",
        **common,
    )

    assert calls == [
        ("heta_eval_sample__corpus_entity_collection", 2560),
        ("heta_eval_sample__corpus_relation_collection", 2560),
    ]
