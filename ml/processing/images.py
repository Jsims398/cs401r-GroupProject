"""Prepare step for the image modalities, ear and skin (architecture.md §5 C7).

Images are not copied. Writes, under `out`:
  manifest.csv   split, root, path, label, class, group
                 root "datasets": path is relative to the folder holding the dataset folders
                 (/opt/ml/input/data in Train, the images input in Evaluate, data/ locally);
                 root "prepared": an app exam image copied into out/app/<examId>/
  splits.json, data_card.json

Splits are the library's: ear by (class, source) per image (the ear datasets have no patient IDs),
skin by lesion, so every image of a lesion stays in one split.
"""
import csv
import os
import shutil
from pathlib import Path

import numpy as np

from mlcommon import contract, log, write_json
from processing import checks, common

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
MIN_SIDE = 64
QUICK_PER_CLASS = {"train": 12, "val": 4, "test": 4}


def _load(modality: str, input_root: Path) -> tuple:
    """(absolute image paths, int labels, groups, sources, classes, split indices)."""
    if modality == "ear":
        from dxai import ear as E
        paths, labels, sources = E.load_ear_data(chile_dir=str(input_root / "ear_chile"),
                                                 ocasd_dir=str(input_root / "ear_ocasd"))
        rel = [Path(p).relative_to(input_root).as_posix() for p in paths]
        return paths, labels, rel, sources, E.EAR_CLASSES, (lambda c: E.ear_stratified_split(
            labels, sources, c["train"], c["val"], seed=c["seed"]))
    if modality == "skin":
        from dxai import skin as S
        paths, labels, lesions = S.load_skin_data(data_dir=str(input_root / "ham10000"))
        return paths, labels, list(lesions), ["ham10000"] * len(paths), S.SKIN_CLASSES, (
            lambda c: S.skin_lesion_split(labels, lesions, c["train"], c["val"], seed=c["seed"]))
    raise ValueError(modality)


def check_images(paths: list) -> int:
    """D4: every image opens with Pillow and is at least MIN_SIDE on each side. Returns how many do."""
    from PIL import Image
    ok, bad = 0, []
    for p in paths:
        try:
            with Image.open(p) as im:
                im.verify()
            with Image.open(p) as im:
                if min(im.size) < MIN_SIDE:
                    raise ValueError(f"{im.size} is smaller than {MIN_SIDE} px")
            ok += 1
        except Exception as err:
            bad.append(f"{Path(p).name}: {err}")
    if bad:
        log(f"{len(bad)} images failed D4, e.g. {bad[:3]}")
    return ok


def load_feedback(snapshot_dir: Path | None, out: Path, classes: list, app_labels: dict) -> tuple:
    """Copy labelled app exam images into out/app/; rows for the manifest."""
    rows, skipped = [], {}
    for row in common.feedback_rows(snapshot_dir):
        cls = app_labels.get(row["truth_label"])
        images = [n for n in row["input_files"].split() if n.lower().endswith(IMAGE_SUFFIXES)]
        if cls is None or not images or row["split"] not in ("train", "field_test"):
            reason = "unknown_label" if cls is None else ("no_image" if not images else "bad_split")
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        rel = f"app/{row['exam_id']}/{images[0]}"
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(snapshot_dir / row["exam_id"] / images[0], out / rel)
        rows.append({"split": row["split"], "root": "prepared", "path": rel, "label": classes.index(cls),
                     "class": cls, "group": f"app:{row['exam_id']}"})
    return rows, skipped


def prepare(modality: str, input_root: Path, out: Path, snapshot_dir: Path | None = None,
            quick: bool = False) -> dict:
    c = contract(modality)
    out.mkdir(parents=True, exist_ok=True)
    versions, results = common.check_sources(input_root, c)

    paths, labels, groups, sources, classes, splitter = _load(modality, input_root)
    if list(classes) != c["classes"]:
        raise checks.ContractError(f"D2: library classes {classes} differ from the contract {c['classes']}")
    labels = np.asarray(labels)
    results.append(checks.check_labels(labels, classes))
    results.append(checks.check_counts(labels, classes, c["expected_counts"],
                                       groups if "patients" in c["expected_counts"] else None))

    tr_i, va_i, te_i = splitter(c["split"])
    if quick:  # a few images per class and split, same code path
        def few(ix, n):
            return np.concatenate([ix[labels[ix] == k][:n] for k in range(len(classes))])
        tr_i, va_i, te_i = few(tr_i, QUICK_PER_CLASS["train"]), few(va_i, QUICK_PER_CLASS["val"]), \
            few(te_i, QUICK_PER_CLASS["test"])
    chosen = np.concatenate([tr_i, va_i, te_i])
    results.append(checks.check_decoded(check_images([paths[i] for i in chosen]), len(chosen)))

    rel = [Path(p).relative_to(input_root).as_posix() for p in paths]
    rows = [{"split": name, "root": "datasets", "path": rel[i], "label": int(labels[i]),
             "class": classes[int(labels[i])], "group": groups[i]}
            for name, ix in (("train", tr_i), ("val", va_i), ("test", te_i)) for i in ix]
    fb_rows, fb_skipped = load_feedback(snapshot_dir, out, list(classes), c["app_labels"])
    rows += fb_rows

    split_groups = {name: sorted({r["group"] for r in rows if r["split"] == name})
                    for name in ("train", "val", "test", "field_test")}
    results.append(checks.check_disjoint_groups(split_groups))
    if not quick:
        results.append(checks.check_min_per_class(
            {name: [r["label"] for r in rows if r["split"] == name] for name in ("val", "test")}, classes,
            c["min_per_class_in_val_and_test"]))

    with open(out / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["split", "root", "path", "label", "class", "group"])
        writer.writeheader()
        writer.writerows(rows)
    write_json(out / "splits.json", {"by": c["split"]["by"], "seed": c["split"]["seed"], **split_groups})
    card = {
        "modality": modality,
        "contract_version": c["contract_version"],
        "quick": quick,
        "sources": {**versions, **({"app_feedback": snapshot_dir.name} if snapshot_dir else {})},
        "feedback_skipped": fb_skipped,
        "classes": list(classes),
        "counts": {name: {cls: sum(1 for r in rows if r["split"] == name and r["label"] == k)
                          for k, cls in enumerate(classes)}
                   for name in ("train", "val", "test", "field_test")},
        "by_source": {s: sources.count(s) for s in sorted(set(sources))},
        "groups": {name: len(g) for name, g in split_groups.items()},
        "checks": results,
    }
    write_json(out / "data_card.json", card)
    for line in results:
        log(line)
    return card


def read_manifest(data_dir: Path, images_root: Path, split: str) -> tuple:
    """(absolute paths, labels, groups) of one split, resolving both roots."""
    paths, labels, groups = [], [], []
    with open(data_dir / "manifest.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["split"] != split:
                continue
            base = images_root if row["root"] == "datasets" else data_dir
            paths.append(str(base / row["path"]))
            labels.append(int(row["label"]))
            groups.append(row["group"])
    return paths, np.asarray(labels, dtype=np.int64), np.asarray(groups, dtype=str)


def default_workers() -> int:
    return 0 if os.name == "nt" else min(4, os.cpu_count() or 1)
