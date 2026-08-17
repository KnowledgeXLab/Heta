"""Sweep ``hetadb.query_defaults.similarity_weight`` across 2wikimultihopqa/hotpotqa/musique/nq/popqa.

For every scanned weight (outer loop) the script:

  1. patches the single ``similarity_weight`` line in ``config.yaml``
     (regex-only replacement, comments and all other keys are preserved);
  2. launches the dataset runs in parallel
     (``python evaluation/run.py --dataset <d> --stages 2+3+4`` each), using a
     fresh ``evaluation/results/query`` per weight;
  3. records ``avg_f1`` (plus sample/failure counts) into
     ``evaluation/results/similarity_sweep.csv`` and ``.json`` right after each
     dataset finishes;
  4. deletes ``evaluation/results/query`` after all three datasets of a weight
     complete, so the next weight starts from a clean slate.

The run interpreter is resolved from ``HETA_SWEEP_PYTHON`` (if set), then the
``heta`` conda env on this machine, then the interpreter running this script.
The last weight's outputs are kept. The original ``config.yaml`` content is
restored byte-for-byte on exit (success or failure). (weight, dataset) pairs
already recorded as ``ok`` in the summary are skipped, and failed datasets are
retried once (sequentially) using their own checkpoints, so the script is safe
to restart.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config.yaml"
RESULTS_DIR = REPO_ROOT / "evaluation" / "results"
QUERY_DIR = RESULTS_DIR / "query"
BACKUP_DIR = RESULTS_DIR / "_pre_sweep_backup"
SUMMARY_CSV = RESULTS_DIR / "similarity_sweep.csv"
SUMMARY_JSON = RESULTS_DIR / "similarity_sweep.json"
LOG_PATH = RESULTS_DIR / "similarity_sweep.log"

WEIGHTS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99, 0.991, 0.992, 0.993, 0.994, 0.995]
DATASETS = ["2wikimultihopqa", "hotpotqa", "musique", "nq", "popqa"]

_SIM_WEIGHT_RE = re.compile(r"(?m)^(\s*similarity_weight\s*:\s*)[\d.]+(\s*#.*)?$")
_SUMMARY_FIELDS = [
    "similarity_weight",
    "dataset",
    "status",
    "sample_count",
    "successful_answers",
    "failed_answers",
    "avg_f1",
]

logger = logging.getLogger("sweep")


def resolve_python() -> Path:
    """Pick the interpreter that can run the evaluation pipeline."""
    override = os.environ.get("HETA_SWEEP_PYTHON")
    if override:
        return Path(override)
    candidates = [
        Path.home() / "miniconda3" / "envs" / "heta" / "bin" / "python",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return Path(sys.executable)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes with a temp file, preserving the original file mode."""
    temporary = path.with_name(f".{path.name}.sweep.tmp")
    temporary.write_bytes(data)
    os.chmod(temporary, path.stat().st_mode)
    os.replace(temporary, path)


def set_similarity_weight(value: float) -> None:
    text = CONFIG_PATH.read_text(encoding="utf-8")
    updated, count = _SIM_WEIGHT_RE.subn(
        lambda match: f"{match.group(1)}{value!r}{match.group(2) or ''}",
        text,
    )
    if count != 1:
        raise RuntimeError(
            f"expected exactly one 'similarity_weight' line in {CONFIG_PATH}, found {count}"
        )
    _atomic_write_bytes(CONFIG_PATH, updated.encode("utf-8"))
    logger.info("set similarity_weight = %s in %s", value, CONFIG_PATH)


def evaluation_command(python_bin: Path, dataset: str) -> list[str]:
    return [
        str(python_bin),
        "evaluation/run.py",
        "--dataset",
        dataset,
        "--stages",
        "2+3+4",
    ]


def run_evaluation(dataset: str, python_bin: Path) -> int:
    logger.info("run | %s", " ".join(evaluation_command(python_bin, dataset)))
    with LOG_PATH.open("a", encoding="utf-8") as output:
        result = subprocess.run(
            evaluation_command(python_bin, dataset),
            cwd=REPO_ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
        )
    return result.returncode


def run_datasets_parallel(python_bin: Path, datasets: list[str]) -> dict[str, int]:
    """Launch one evaluation process per dataset and wait for all of them."""
    with LOG_PATH.open("a", encoding="utf-8") as output:
        processes: dict[str, subprocess.Popen] = {}
        for dataset in datasets:
            command = evaluation_command(python_bin, dataset)
            logger.info("run (parallel) | %s", " ".join(command))
            processes[dataset] = subprocess.Popen(
                command,
                cwd=REPO_ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
                text=True,
            )
        return_codes = {}
        for dataset, process in processes.items():
            return_codes[dataset] = process.wait()
    return return_codes


def read_metrics(dataset: str) -> dict[str, object] | None:
    metrics_path = QUERY_DIR / dataset / "naive" / "evaluation_results.json"
    if not metrics_path.exists():
        return None
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    return {
        "sample_count": payload.get("sample_count"),
        "successful_answers": payload.get("successful_answers"),
        "failed_answers": payload.get("failed_answers"),
        "avg_f1": payload.get("avg_f1"),
    }


def load_rows() -> list[dict[str, str]]:
    if not SUMMARY_CSV.exists():
        return []
    with SUMMARY_CSV.open("r", encoding="utf-8", newline="") as stream:
        return [row for row in csv.DictReader(stream)]


def save_rows(rows: list[dict[str, str]]) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with SUMMARY_CSV.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=_SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    SUMMARY_JSON.write_text(
        json.dumps(
            {
                "weights": [str(weight) for weight in WEIGHTS],
                "datasets": DATASETS,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    logger.info("summary updated | rows=%d | %s", len(rows), SUMMARY_CSV)


def backup_existing_naive_results() -> None:
    source = QUERY_DIR / "nq" / "naive"
    if not source.exists():
        return
    destination = BACKUP_DIR / "nq_naive_orig"
    if destination.exists():
        logger.warning("backup target already exists, skipping move: %s", destination)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    logger.info("moved previous nq/naive results -> %s", destination)


def cleanup_query_dir() -> None:
    if str(QUERY_DIR).startswith(str(RESULTS_DIR)) and QUERY_DIR != RESULTS_DIR:
        shutil.rmtree(QUERY_DIR, ignore_errors=True)
        logger.info("deleted %s", QUERY_DIR)
    else:
        raise RuntimeError(f"refusing to delete unexpected path: {QUERY_DIR}")


def print_best_weights(rows: list[dict[str, str]]) -> None:
    logger.info("best weight per dataset (by avg_f1):")
    for dataset in DATASETS:
        candidates = [
            row for row in rows
            if row["dataset"] == dataset and row["status"] == "ok" and row["avg_f1"]
        ]
        if not candidates:
            logger.info("  %s: no successful run recorded", dataset)
            continue
        best = max(candidates, key=lambda row: float(row["avg_f1"]))
        logger.info(
            "  %s: %s (avg_f1=%s)",
            dataset,
            best["similarity_weight"],
            best["avg_f1"],
        )


def main() -> int:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
        ],
    )
    if not CONFIG_PATH.exists():
        logger.error("missing %s", CONFIG_PATH)
        return 1

    python_bin = resolve_python()
    logger.info("using interpreter: %s", python_bin)

    original_config = CONFIG_PATH.read_bytes()
    rows = load_rows()
    try:
        backup_existing_naive_results()
        for weight in WEIGHTS:
            logger.info("=== weight %s ===", weight)
            set_similarity_weight(weight)
            pending = [
                dataset for dataset in DATASETS
                if not any(
                    row["similarity_weight"] == str(weight)
                    and row["dataset"] == dataset
                    and row["status"] == "ok"
                    for row in rows
                )
            ]
            if not pending:
                logger.info("all datasets already recorded for weight=%s", weight)
                if weight != WEIGHTS[-1]:
                    cleanup_query_dir()
                continue

            return_codes = run_datasets_parallel(python_bin, pending)
            for dataset in pending:
                return_code = return_codes[dataset]
                if return_code != 0 or read_metrics(dataset) is None:
                    logger.warning(
                        "parallel run failed or produced no metrics (rc=%s) for "
                        "weight=%s dataset=%s; retrying once",
                        return_code,
                        weight,
                        dataset,
                    )
                    return_code = run_evaluation(dataset, python_bin)

                metrics = read_metrics(dataset)
                row: dict[str, str] = {
                    "similarity_weight": str(weight),
                    "dataset": dataset,
                    "status": "ok" if return_code == 0 and metrics else "failed",
                }
                if metrics:
                    row.update({key: str(value) for key, value in metrics.items()})
                rows.append(row)
                save_rows(rows)
                if row["status"] == "ok":
                    logger.info(
                        "done | weight=%s dataset=%s avg_f1=%s",
                        weight,
                        dataset,
                        row.get("avg_f1"),
                    )
                else:
                    logger.error(
                        "failed | weight=%s dataset=%s (rc=%s, metrics=%s)",
                        weight,
                        dataset,
                        return_code,
                        metrics,
                    )

            if weight != WEIGHTS[-1]:
                cleanup_query_dir()
    finally:
        if CONFIG_PATH.read_bytes() != original_config:
            _atomic_write_bytes(CONFIG_PATH, original_config)
            logger.info("restored %s to its original content", CONFIG_PATH)

    print_best_weights(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
