from __future__ import annotations

import json

import pytest

from evaluation.checkpoint import AppendOnlyCheckpoint, ManifestMismatchError, ensure_manifest


def test_checkpoint_repairs_incomplete_tail(tmp_path):
    path = tmp_path / "checkpoint.jsonl"
    path.write_bytes(b'{"id":"one","status":"success"}\n{"id":"two"')

    checkpoint = AppendOnlyCheckpoint(path)
    assert checkpoint.successful_ids() == {"one"}
    assert path.read_bytes().endswith(b"\n")
    assert b"two" not in path.read_bytes()


def test_latest_success_wins_and_later_failure_does_not_erase_it(tmp_path):
    checkpoint = AppendOnlyCheckpoint(tmp_path / "checkpoint.jsonl")
    checkpoint.append({"id": "a", "status": "failed", "value": 0})
    checkpoint.append({"id": "a", "status": "success", "value": 1})
    checkpoint.append({"id": "a", "status": "failed", "value": 2})
    checkpoint.append({"id": "a", "status": "success", "value": 3})

    assert checkpoint.load_latest()["a"]["value"] == 3
    assert checkpoint.successful_ids() == {"a"}


def test_valid_final_record_without_newline_is_preserved(tmp_path):
    path = tmp_path / "checkpoint.jsonl"
    path.write_text(json.dumps({"id": "a", "status": "success"}), encoding="utf-8")
    checkpoint = AppendOnlyCheckpoint(path)
    assert checkpoint.successful_ids() == {"a"}
    assert path.read_bytes().endswith(b"\n")


def test_manifest_mismatch_is_rejected(tmp_path):
    path = tmp_path / "manifest.json"
    ensure_manifest(path, {"top_k": 10})
    ensure_manifest(path, {"top_k": 10})
    with pytest.raises(ManifestMismatchError):
        ensure_manifest(path, {"top_k": 20})

