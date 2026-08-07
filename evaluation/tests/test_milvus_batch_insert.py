from __future__ import annotations

import unittest
from types import SimpleNamespace

from hetadb.core.db_build.vector_db import vector_db


class _RecordingCollection:
    def __init__(self, dim: int) -> None:
        self.schema = SimpleNamespace(
            fields=[SimpleNamespace(name="embedding", params={"dim": dim})],
        )
        self.insert_calls: list[list[list[object]]] = []
        self.flush_calls = 0

    def insert(self, columns: list[list[object]]) -> None:
        self.insert_calls.append(columns)

    def flush(self) -> None:
        self.flush_calls += 1


def _batch_lengths(collection: _RecordingCollection) -> list[int]:
    return [len(columns[0]) for columns in collection.insert_calls]


class MilvusBatchInsertTests(unittest.TestCase):
    def test_node_insert_uses_bounded_default_batches(self) -> None:
        collection = _RecordingCollection(dim=3)
        records = [
            {
                "Id": f"node-{index}",
                "NodeName": f"Node {index}",
                "Description": f"Description {index}",
                "embedding": [0.1, 0.2, 0.3],
            }
            for index in range(2001)
        ]

        vector_db.insert_nodes_records_to_milvus(collection, records)

        self.assertEqual(_batch_lengths(collection), [1000, 1000, 1])
        self.assertEqual(
            [
                record_id
                for columns in collection.insert_calls
                for record_id in columns[0]
            ],
            [f"node-{index}" for index in range(2001)],
        )
        self.assertEqual(collection.flush_calls, 1)

    def test_relation_insert_is_split_into_bounded_batches(self) -> None:
        collection = _RecordingCollection(dim=3)
        records = [
            {
                "Id": f"relation-{index}",
                "Node1": f"Node {index}",
                "Node2": f"Node {index + 1}",
                "Relation": "related_to",
                "Description": f"Description {index}",
                "embedding": [0.1, 0.2, 0.3],
            }
            for index in range(5)
        ]

        vector_db.insert_relations_to_milvus(collection, records, batch_size=2)

        self.assertEqual(_batch_lengths(collection), [2, 2, 1])
        self.assertEqual(
            [
                record_id
                for columns in collection.insert_calls
                for record_id in columns[0]
            ],
            [f"relation-{index}" for index in range(5)],
        )
        self.assertEqual(collection.flush_calls, 1)

    def test_insert_rejects_non_positive_batch_size(self) -> None:
        for insert_records in (
            vector_db.insert_nodes_records_to_milvus,
            vector_db.insert_relations_to_milvus,
        ):
            with self.subTest(insert_records=insert_records.__name__):
                collection = _RecordingCollection(dim=3)
                with self.assertRaisesRegex(
                    ValueError, "batch_size must be greater than zero",
                ):
                    insert_records(
                        collection,
                        [{"embedding": [0.1, 0.2, 0.3]}],
                        batch_size=0,
                    )
