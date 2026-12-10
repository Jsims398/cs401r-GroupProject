"""Helpers shared by the Prepare modules."""
import csv
import importlib.util
import json
from pathlib import Path

from processing import checks

ML_ROOT = Path(__file__).resolve().parents[1]


def _manifest_module():
    spec = importlib.util.spec_from_file_location("manifest", ML_ROOT / "datasets" / "manifest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dataset_version(root: Path) -> str:
    """D1, first half: re-hash every file against the folder's _manifest.json; return the manifest hash."""
    manifest = _manifest_module()
    problems = manifest.verify_folder(root)
    if problems:
        raise checks.ContractError(f"D1 {root.name}: files differ from _manifest.json: {problems[:5]}")
    return json.loads((root / manifest.MANIFEST_NAME).read_text(encoding="utf-8"))["files_sha256"]


def check_sources(input_root: Path, contract: dict) -> tuple:
    """D1 for every source in the contract. Returns ({source: version}, [check lines])."""
    versions, lines = {}, []
    for name, source in contract["sources"].items():
        if source.get("optional") and not (input_root / name).exists():
            lines.append(f"D1 {name}: not present (optional), skipped")
            continue
        versions[name] = dataset_version(input_root / name)
        lines.append(checks.check_manifest_hash(name, versions[name], source["files_sha256"]))
    return versions, lines


def feedback_rows(snapshot_dir: Path | None):
    """Rows of an app_feedback snapshot's labels.csv (exam_id, truth_label, split, input_files)."""
    if snapshot_dir is None or not (snapshot_dir / "labels.csv").exists():
        return []
    with open(snapshot_dir / "labels.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
