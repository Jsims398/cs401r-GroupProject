"""Dataset manifests: the dataset version used throughout the pipeline.

Design: docs/architecture.md §4.2. One manifest per source folder, stored next to the data as
``_manifest.json``. Its ``files_sha256`` is the dataset version: the SHA-256 of the sorted lines
``"<relative/posix/path> <file sha256>"`` for every file in the folder except the files in
``EXCLUDED`` (bookkeeping files whose content changes without the data changing).

The same ``dataset_hash`` function is used when uploading (scripts/upload-datasets.sh) and by the
Prepare step, which re-hashes what it actually read and refuses to run on a mismatch.

CLI (standard library only):
    python ml/datasets/manifest.py build  data/icbhi_2017 [--uploaded-by ARN]
    python ml/datasets/manifest.py verify data/icbhi_2017
"""

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

MANIFEST_NAME = "_manifest.json"
SOURCE_NAME = "_source.json"
EXCLUDED = {MANIFEST_NAME, SOURCE_NAME}
EXCLUDED_SUFFIXES = {".npz", ".part"}      # caches and partial downloads are never data
MANIFEST_VERSION = 1
_CHUNK = 1024 * 1024


def _included(rel_path):
    return rel_path.name not in EXCLUDED and rel_path.suffix.lower() not in EXCLUDED_SUFFIXES


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def list_files(root):
    """Relative POSIX paths of the data files under root, sorted."""
    root = Path(root)
    rels = (p.relative_to(root) for p in root.rglob("*") if p.is_file())
    return sorted(r.as_posix() for r in rels if _included(r))


def dataset_hash(entries):
    """entries: iterable of (relative_posix_path, sha256). Order does not matter."""
    lines = sorted(f"{path} {sha}" for path, sha in entries)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def hash_folder(root):
    """Return (files, files_sha256, total_bytes); files = [{path, sha256, bytes}]."""
    root = Path(root)
    files = []
    for rel in list_files(root):
        p = root / rel
        files.append({"path": rel, "sha256": file_sha256(p), "bytes": p.stat().st_size})
    return files, dataset_hash((f["path"], f["sha256"]) for f in files), sum(f["bytes"] for f in files)


def build_manifest(root, uploaded_by=None):
    """Hash root and write root/_manifest.json. Provenance comes from root/_source.json if present."""
    root = Path(root)
    source = {}
    if (root / SOURCE_NAME).exists():
        source = json.loads((root / SOURCE_NAME).read_text(encoding="utf-8"))
    files, files_sha256, total = hash_folder(root)
    if not files:
        raise ValueError(f"{root} holds no data files")
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "source": source.get("source", root.name),
        "modality": source.get("modality"),
        "origin": source.get("origin"),
        "license": source.get("license"),
        "retrieved_at": source.get("retrieved_at"),
        "tls_verified": source.get("tls_verified"),
        "archives": source.get("archives", []),
        "uploaded_by": uploaded_by,
        "uploaded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds") if uploaded_by else None,
        "file_count": len(files),
        "total_bytes": total,
        "files_sha256": files_sha256,
        "hash_rule": "sha256 of sorted '<path> <sha256>' lines, excluding "
                     + ", ".join(sorted(EXCLUDED)) + " and *" + ", *".join(sorted(EXCLUDED_SUFFIXES)),
        "files": files,
    }
    (root / MANIFEST_NAME).write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    return manifest


def verify_folder(root):
    """Re-hash root and compare with its manifest. Returns a list of problems (empty = OK)."""
    root = Path(root)
    manifest = json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
    files, files_sha256, _ = hash_folder(root)
    if files_sha256 == manifest["files_sha256"]:
        return []
    expected = {f["path"]: f["sha256"] for f in manifest["files"]}
    actual = {f["path"]: f["sha256"] for f in files}
    problems = [f"missing: {p}" for p in sorted(expected.keys() - actual.keys())]
    problems += [f"unexpected: {p}" for p in sorted(actual.keys() - expected.keys())]
    problems += [f"changed: {p}" for p in sorted(expected.keys() & actual.keys()) if expected[p] != actual[p]]
    return problems or ["dataset hash differs (manifest file list may have been edited)"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build or verify a dataset manifest.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("folder", type=Path)
    b.add_argument("--uploaded-by", default=None)
    v = sub.add_parser("verify")
    v.add_argument("folder", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "build":
        m = build_manifest(args.folder, args.uploaded_by)
        print(f"{args.folder}: {m['file_count']} files, {m['total_bytes'] / 2**20:.1f} MB, "
              f"version {m['files_sha256'][:12]}")
        return 0
    problems = verify_folder(args.folder)
    for p in problems[:20]:
        print(p)
    if len(problems) > 20:
        print(f"... and {len(problems) - 20} more")
    print(f"{args.folder}: {'OK' if not problems else 'MISMATCH'}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
