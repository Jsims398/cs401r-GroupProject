"""Prepare step for lung (ICBHI 2017 + labelled app exams).

Writes, under `out`:
  train.npz, val.npz, test.npz, field_test.npz   X (N, 2, 64, 309) float32, y (N,) 4-class index, groups (N,),
                   ids (N,) icbhi_2017/<wav>@<start>-<end> or app_feedback/<examId> (Feature Store sample_id)
  splits.json      groups per split (patients; app exams as "app:<examId>")
  data_card.json   sources and versions, counts per split and class, contract check results

Preprocessing is the library's (dxai.lung), so it is identical to what baseline-1 was trained with.
"""
import csv
from pathlib import Path

import numpy as np

from mlcommon import contract, log, write_json
from processing import checks


def _dataset_version(root: Path) -> str:
    import importlib.util
    spec = importlib.util.spec_from_file_location("manifest", Path(__file__).resolve().parents[1] / "datasets" / "manifest.py")
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)
    problems = manifest.verify_folder(root)
    if problems:
        raise checks.ContractError(f"D1 {root.name}: files differ from _manifest.json: {problems[:5]}")
    import json
    return json.loads((root / manifest.MANIFEST_NAME).read_text(encoding="utf-8"))["files_sha256"]


def _app_cycle(path: Path):
    """One app recording -> one 5 s spectrogram, with the same steps as an ICBHI cycle."""
    from dxai import lung as L
    from dxai.core import (butter_bandpass_filter, compute_mel_spectrogram, normalize_signal,
                           read_wav_raw, resample_signal)
    signal, sr = read_wav_raw(str(path))
    signal = resample_signal(signal, sr, L.LUNG_TARGET_SR)
    signal = normalize_signal(signal)
    signal = butter_bandpass_filter(signal, L.LUNG_FMIN, L.LUNG_FMAX, L.LUNG_TARGET_SR, order=4)
    return compute_mel_spectrogram(signal, L.LUNG_TARGET_SR, n_fft=L.LUNG_N_FFT, hop_length=L.LUNG_HOP_LENGTH,
                                   n_mels=L.LUNG_N_MELS, fmin=L.LUNG_FMIN, fmax=L.LUNG_FMAX,
                                   target_len=L.LUNG_TARGET_SAMPLES)


def load_feedback(snapshot_dir: Path, app_labels: dict, classes: list) -> tuple:
    """Labelled app exams from an app_feedback snapshot -> {split: (X, y, groups)}, skipped counts."""
    out = {"train": ([], [], [], []), "field_test": ([], [], [], [])}
    skipped = {}
    labels_csv = snapshot_dir / "labels.csv"
    if not labels_csv.exists():
        return out, skipped
    with open(labels_csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cls = app_labels.get(row["truth_label"])
            wavs = [n for n in row["input_files"].split() if n.lower().endswith(".wav")]
            if cls is None or not wavs or row["split"] not in out:
                reason = "unknown_label" if cls is None else ("no_wav" if not wavs else "bad_split")
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            try:
                mel = _app_cycle(snapshot_dir / row["exam_id"] / wavs[0])
            except Exception as err:  # a bad upload must not stop training on the rest
                log(f"skipping app exam {row['exam_id']}: {err}")
                skipped["decode_error"] = skipped.get("decode_error", 0) + 1
                continue
            X, y, g, ids = out[row["split"]]
            X.append(mel)
            y.append(classes.index(cls))
            g.append(f"app:{row['exam_id']}")
            ids.append(f"app_feedback/{row['exam_id']}")
    return out, skipped


def _save(path: Path, X, y, groups, ids) -> None:
    X = np.asarray(X, dtype=np.float32) if len(X) else np.zeros((0, 2, 64, 309), dtype=np.float32)
    np.savez(path, X=X, y=np.asarray(y, dtype=np.int64), groups=np.asarray(groups, dtype=str),
             ids=np.asarray(ids, dtype=str))


def cycle_id(cycle: dict) -> str:
    return f"icbhi_2017/{cycle['file']}@{cycle['start']:.3f}-{cycle['end']:.3f}"


def prepare(icbhi_root: Path, out: Path, snapshot_dir: Path | None = None, quick: bool = False) -> dict:
    from dxai import lung as L

    c = contract("lung")
    classes = c["classes"]
    results = []
    out.mkdir(parents=True, exist_ok=True)

    version = _dataset_version(icbhi_root)
    results.append(checks.check_manifest_hash("icbhi_2017", version, c["sources"]["icbhi_2017"]["files_sha256"]))

    audio_dir = icbhi_root / "audio_and_txt_files"
    cycles = L.parse_icbhi_annotations(str(audio_dir))
    labels_all = np.array([cy["label"] for cy in cycles])
    results.append(checks.check_counts(labels_all, classes, c["expected_counts"], [cy["patient_id"] for cy in cycles]))

    split = c["split"]
    tr_c, va_c, te_c = L.patient_stratified_split(cycles, split["train"], split["val"], seed=split["seed"])
    if quick:  # cheap end-to-end check: a few patients per split, same code path
        keep = lambda cs, n: [cy for cy in cs if cy["patient_id"] in sorted({x["patient_id"] for x in cs})[:n]]
        tr_c, va_c, te_c = keep(tr_c, 12), keep(va_c, 6), keep(te_c, 6)
    log(f"cycles: train {len(tr_c)}, val {len(va_c)}, test {len(te_c)}")

    wanted = tr_c + va_c + te_c
    kept = []
    specs, labels, pids, _ = L.load_lung_spectrograms(wanted, use_cache=False, audio_dir=str(audio_dir),
                                                      cache_path=None, kept_out=kept)
    ids = np.asarray([cycle_id(wanted[i]) for i in kept], dtype=str)
    results.append(checks.check_decoded(len(labels), len(wanted)))
    results.append(checks.check_labels(labels, classes))
    tr_i, va_i, te_i = L.build_lung_split_indices(pids, tr_c, va_c, te_c)
    pids = np.asarray(pids)

    feedback, fb_skipped = ({"train": ([], [], [], []), "field_test": ([], [], [], [])}, {})
    if snapshot_dir:
        feedback, fb_skipped = load_feedback(snapshot_dir, c["app_labels"], classes)
    fb_tr, fb_ft = feedback["train"], feedback["field_test"]

    parts = {
        "train": (np.concatenate([specs[tr_i], np.asarray(fb_tr[0], np.float32).reshape(-1, *specs.shape[1:])]),
                  np.concatenate([labels[tr_i], np.asarray(fb_tr[1], np.int64)]),
                  np.concatenate([pids[tr_i], np.asarray(fb_tr[2], dtype=str)]),
                  np.concatenate([ids[tr_i], np.asarray(fb_tr[3], dtype=str)])),
        "val": (specs[va_i], labels[va_i], pids[va_i], ids[va_i]),
        "test": (specs[te_i], labels[te_i], pids[te_i], ids[te_i]),
        "field_test": fb_ft,
    }
    groups = {k: sorted(set(map(str, v[2]))) for k, v in parts.items()}
    results.append(checks.check_disjoint_groups(groups))
    if not quick:
        results.append(checks.check_min_per_class({"val": parts["val"][1], "test": parts["test"][1]}, classes,
                                                  c["min_per_class_in_val_and_test"]))

    for name, (X, y, g, i) in parts.items():
        _save(out / f"{name}.npz", X, y, g, i)
    write_json(out / "splits.json", {"by": "patient (app exams: examId)", "seed": split["seed"], **groups})
    card = {
        "modality": "lung",
        "contract_version": c["contract_version"],
        "quick": quick,
        "sources": {"icbhi_2017": version, **({"app_feedback": snapshot_dir.name} if snapshot_dir else {})},
        "feedback_skipped": fb_skipped,
        "classes": classes,
        "counts": {name: {cls: int((np.asarray(y) == i).sum()) for i, cls in enumerate(classes)}
                   for name, (_, y, _, _) in parts.items()},
        "groups": {name: len(g) for name, g in groups.items()},
        "checks": results,
    }
    write_json(out / "data_card.json", card)
    for line in results:
        log(line)
    return card
