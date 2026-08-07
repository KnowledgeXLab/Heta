from __future__ import annotations

import json

import pytest

from evaluation.adapters.hetadb_adapter import EVALUATION_KB_KIND, HetaDBAdapter
from evaluation.config import DatasetSpec


def test_evaluation_kb_marker_prevents_overwriting_user_kb(tmp_path):
    spec = DatasetSpec("sample", tmp_path / "qa", "sample", tmp_path / "corpus", "eval_sample")
    adapter = HetaDBAdapter()
    adapter._workspace_root = tmp_path / "workspace"

    user_kb = adapter.workspace_root / "kb" / spec.kb_id
    user_kb.mkdir(parents=True)
    (user_kb / "_meta.json").write_text(json.dumps({"created_at": "user"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="non-evaluation"):
        adapter._ensure_evaluation_kb(spec)


def test_owned_evaluation_kb_is_recognized(tmp_path):
    spec = DatasetSpec("sample", tmp_path / "qa", "sample", tmp_path / "corpus", "eval_sample")
    adapter = HetaDBAdapter()
    adapter._workspace_root = tmp_path / "workspace"
    kb_path = adapter._ensure_evaluation_kb(spec)
    dataset_meta = kb_path / spec.kb_dataset / "_meta.json"
    dataset_meta.parent.mkdir()
    dataset_meta.write_text("{}", encoding="utf-8")

    metadata = json.loads((kb_path / "_meta.json").read_text(encoding="utf-8"))
    assert metadata["kind"] == EVALUATION_KB_KIND
    assert adapter.physical_index_exists(spec)
    adapter.record_index_fingerprint(spec, "fingerprint-v1")
    assert adapter.physical_index_fingerprint(spec) == "fingerprint-v1"
