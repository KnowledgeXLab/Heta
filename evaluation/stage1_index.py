"""Stage 1: create and validate isolated physical HetaDB indexes."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evaluation.checkpoint import ManifestMismatchError, atomic_write_json
from evaluation.config import DatasetSpec, index_manifest_path


def sha256_file(path: Path, block_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(block_size):
            digest.update(block)
    return digest.hexdigest()


def _fingerprint(signature: dict[str, Any]) -> str:
    payload = json.dumps(signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_index_signature(
    spec: DatasetSpec,
    adapter,
    max_kg_samples: int | None,
) -> dict[str, Any]:
    return {
        "version": 1,
        "corpus_key": spec.corpus_key,
        "corpus_path": str(spec.corpus_path.resolve()),
        "corpus_sha256": sha256_file(spec.corpus_path),
        "max_kg_samples": max_kg_samples,
        "kb_id": spec.kb_id,
        "kb_dataset": spec.kb_dataset,
        "index_config": adapter.index_config_snapshot(),
    }


def run_stage1(
    spec: DatasetSpec,
    adapter,
    results_dir: Path,
    max_kg_samples: int | None = None,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Build one corpus index, skipping only when manifest and physical KB match."""
    manifest_path = index_manifest_path(results_dir, spec.corpus_key)
    signature = build_index_signature(spec, adapter, max_kg_samples)
    fingerprint = _fingerprint(signature)
    existing: dict[str, Any] | None = None
    physical_exists = adapter.physical_index_exists(spec)
    physical_fingerprint = (
        adapter.physical_index_fingerprint(spec)
        if hasattr(adapter, "physical_index_fingerprint")
        else fingerprint if physical_exists else None
    )
    if manifest_path.exists():
        with manifest_path.open("r", encoding="utf-8") as stream:
            existing = json.load(stream)
        if existing.get("signature") != signature and not force_rebuild:
            raise ManifestMismatchError(
                f"Index manifest mismatch for {spec.corpus_key}; rerun with --force-rebuild"
            )
        if (
            existing.get("signature") == signature
            and existing.get("fingerprint") == fingerprint
            and physical_exists
            and physical_fingerprint == fingerprint
            and not force_rebuild
        ):
            return existing

    if physical_exists and physical_fingerprint != fingerprint and not force_rebuild:
        raise ManifestMismatchError(
            f"Physical index mismatch for {spec.corpus_key}; rerun with --force-rebuild"
        )
    if (
        existing is None
        and physical_exists
        and physical_fingerprint == fingerprint
        and not force_rebuild
    ):
        manifest = {
            "signature": signature,
            "fingerprint": fingerprint,
            "reused_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(manifest_path, manifest)
        return manifest

    adapter.build_index(spec, max_samples=max_kg_samples)
    if hasattr(adapter, "record_index_fingerprint"):
        adapter.record_index_fingerprint(spec, fingerprint)
    manifest = {
        "signature": signature,
        "fingerprint": fingerprint,
        "built_at": datetime.now(timezone.utc).isoformat(),
    }
    atomic_write_json(manifest_path, manifest)
    return manifest


def load_index_manifest(spec: DatasetSpec, results_dir: Path) -> dict[str, Any]:
    path = index_manifest_path(results_dir, spec.corpus_key)
    if not path.exists():
        raise FileNotFoundError(f"Missing stage-1 index manifest: {path}")
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)
