"""Crash-safe JSON/JSONL persistence used by evaluation stages."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class ManifestMismatchError(RuntimeError):
    """Raised when existing results were produced with incompatible inputs."""


def atomic_write_json(path: Path | str, value: Any) -> None:
    """Write public JSON through an fsynced temporary file and atomic replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def repair_jsonl_tail(path: Path | str) -> None:
    """Remove only an invalid final JSONL fragment, preserving valid records."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return
    data = path.read_bytes()
    lines = data.splitlines(keepends=True)
    valid_end = 0
    append_newline = False
    for index, line in enumerate(lines):
        payload = line.strip()
        if not payload:
            valid_end += len(line)
            continue
        try:
            json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if index != len(lines) - 1:
                raise ValueError(f"Corrupt non-tail JSONL record in {path}") from exc
            break
        valid_end += len(line)
        append_newline = index == len(lines) - 1 and not line.endswith(b"\n")

    with path.open("r+b") as stream:
        if valid_end != len(data):
            stream.truncate(valid_end)
        if append_newline:
            stream.seek(0, os.SEEK_END)
            stream.write(b"\n")
        stream.flush()
        os.fsync(stream.fileno())


class AppendOnlyCheckpoint:
    """Append-only checkpoint whose state prefers the latest successful record."""

    def __init__(self, path: Path | str, resume: bool = True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not resume and self.path.exists():
            self.path.unlink()
        repair_jsonl_tail(self.path)

    def append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())

    def load_latest(self) -> dict[str, dict[str, Any]]:
        """Load last success per ID; failures only count until an ID succeeds."""
        state: dict[str, dict[str, Any]] = {}
        successful: set[str] = set()
        if not self.path.exists():
            return state
        with self.path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                record = json.loads(line)
                record_id = str(record["id"])
                if record.get("status") == "success":
                    state[record_id] = record
                    successful.add(record_id)
                elif record_id not in successful:
                    state[record_id] = record
        return state

    def successful_ids(self) -> set[str]:
        return {
            record_id
            for record_id, record in self.load_latest().items()
            if record.get("status") == "success"
        }


def ensure_manifest(path: Path | str, parameters: dict[str, Any]) -> dict[str, Any]:
    """Create a run manifest or reject incompatible existing parameters."""
    path = Path(path)
    if path.exists():
        with path.open("r", encoding="utf-8") as stream:
            existing = json.load(stream)
        if existing.get("parameters") != parameters:
            raise ManifestMismatchError(
                f"Manifest mismatch at {path}; use a different results directory "
                "or remove stale query results"
            )
        return existing
    manifest = {"version": 1, "parameters": parameters}
    atomic_write_json(path, manifest)
    return manifest
