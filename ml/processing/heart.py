"""Prepare step for heart (PhysioNet 2016 + CirCor 2022 + labelled app exams).

Writes, under `out`:
  train.npz, val.npz, test.npz, field_test.npz
      X (N, 2, 64, 157) float32, y (N, 3) float32, mask (N, 3) float32, groups (N,),
      ids (N,) <source>/<record> or app_feedback/<examId> (Feature Store sample_id)
      heads: [audible_abnormal, has_systolic_murmur, has_diastolic_murmur]; mask 0 = no label for that head
  splits.json, data_card.json

Preprocessing is the library's (dxai.heart constants and dxai.core functions), step for step as in
load_all_spectrograms / load_circor_spectrograms, but without their .npz caches and with a
subset for Quick runs, and with one deliberate difference: 157 time frames instead of 153.
The app's model takes [2, 64, 157] (spec output_shape, and baseline-1's ONNX has the time axis
fixed at 157), but the library's STFT of 40000 samples gives 1 + (40000 - 1024) // 256 = 153. So the
10 s signal is zero-padded to 40960 samples, (157 - 1) * 256 + 1024, before the STFT: training,
evaluation and the app's input shape then agree, and candidate and champion see the same inputs.
How the app itself reaches 157 frames is an open question for the app team (architecture.md Q19). Yaseen 2018, part of baseline-1's training data, is not in S3 (no licence
check yet), so a pipeline model trains on the other two sources; the data card says so.
"""
import csv
import os
from pathlib import Path

import numpy as np

from mlcommon import contract, log, write_json
from processing import checks, common

HEADS = 3
TIME_FRAMES = 157                                   # the app's input width
STFT_SAMPLES = (TIME_FRAMES - 1) * 256 + 1024       # 40960 with HEART_HOP_LENGTH 256, HEART_N_FFT 1024
PHYSIONET = "challenge-2016"
CIRCOR = "circor_2022"
APP_LABELS = {"normal": 0.0, "refer": 1.0}


def mel_from_signal(sig, fs):
    """One recording -> [2, 64, 157] log-mel + delta, as dxai.heart's loaders do it but padded to 157 frames."""
    from dxai import heart as H
    from dxai.core import butter_bandpass_filter, compute_mel_spectrogram, normalize_signal, resample_signal
    sig = np.nan_to_num(np.asarray(sig, dtype=np.float64), nan=0.0)
    if fs != H.HEART_FS:
        sig = resample_signal(sig, fs, H.HEART_FS)
    if len(sig) > H.HEART_TARGET_SAMPLES:
        sig = sig[:H.HEART_TARGET_SAMPLES]
    sig = normalize_signal(sig)
    filtered = butter_bandpass_filter(sig, H.HEART_LOWCUT, H.HEART_HIGHCUT, H.HEART_FS)
    return compute_mel_spectrogram(filtered, H.HEART_FS, n_fft=H.HEART_N_FFT, hop_length=H.HEART_HOP_LENGTH,
                                   n_mels=H.HEART_N_MELS, fmin=H.HEART_LOWCUT, fmax=H.HEART_HIGHCUT,
                                   target_len=STFT_SAMPLES)


def physionet_records(root: Path) -> list:
    """Every PhysioNet 2016 record: only the audible_abnormal head is labelled."""
    from dxai import heart as H
    records = []
    for sub in H.TRAINING_SUBFOLDERS:
        with open(root / sub / "REFERENCE.csv", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split(",")
                if len(parts) == 2:
                    records.append({"source": PHYSIONET, "path": root / sub / parts[0], "kind": "wfdb",
                                    "label": [1.0 if int(parts[1]) == 1 else 0.0, 0.0, 0.0],
                                    "mask": [1.0, 0.0, 0.0], "group": f"physio_{sub}_{parts[0]}",
                                    "id": f"{PHYSIONET}/{sub}/{parts[0]}"})
    return records


def circor_records(root: Path) -> list:
    """Every CirCor recording of a patient with Murmur Present/Absent (Unknown skipped, as baseline-1)."""
    from dxai import heart as H
    wavs = sorted(p.name for p in (root / "training_data").glob("*.wav"))
    by_patient = {}
    for name in wavs:
        by_patient.setdefault(name.split("_", 1)[0], []).append(name)
    records = []
    for pid, label, mask in H.parse_circor_metadata(csv_path=str(root / "training_data.csv"), include_unknown=False):
        for name in by_patient.get(str(pid), []):
            records.append({"source": CIRCOR, "path": root / "training_data" / name, "kind": "wav",
                            "label": [float(v) for v in label], "mask": [float(v) for v in mask],
                            "group": f"circor_{pid}", "id": f"{CIRCOR}/{name}"})
    return records


def decode(record: dict):
    from dxai import heart as H
    from dxai.core import read_wav_raw
    if record["kind"] == "wfdb":
        import wfdb
        header = wfdb.rdheader(str(record["path"]))
        native_target = int(H.HEART_TARGET_SAMPLES * header.fs / H.HEART_FS)
        rec = wfdb.rdrecord(str(record["path"]), sampto=min(header.sig_len, native_target))
        return mel_from_signal(rec.p_signal[:, 0], rec.fs)
    sig, sr = read_wav_raw(str(record["path"]))
    return mel_from_signal(sig, sr)


def load_feedback(snapshot_dir: Path | None) -> tuple:
    """Labelled app exams -> records per split (normal/refer supervise audible_abnormal only)."""
    out, skipped = {"train": [], "field_test": []}, {}
    for row in common.feedback_rows(snapshot_dir):
        value = APP_LABELS.get(row["truth_label"])
        wavs = [n for n in row["input_files"].split() if n.lower().endswith(".wav")]
        if value is None or not wavs or row["split"] not in out:
            reason = "unknown_label" if value is None else ("no_wav" if not wavs else "bad_split")
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        out[row["split"]].append({"source": "app_feedback", "path": snapshot_dir / row["exam_id"] / wavs[0],
                                  "kind": "wav", "label": [value, 0.0, 0.0], "mask": [1.0, 0.0, 0.0],
                                  "group": f"app:{row['exam_id']}", "id": f"app_feedback/{row['exam_id']}"})
    return out, skipped


def _decode_all(records: list) -> tuple:
    X, kept, failed = [], [], []
    for i, record in enumerate(records):
        try:
            X.append(decode(record))
            kept.append(record)
        except Exception as err:  # counted by D4; a few bad files must not stop the run
            failed.append(f"{record['path'].name}: {err}")
        if (i + 1) % 1000 == 0:
            log(f"decoded {i + 1}/{len(records)}")
    if failed:
        log(f"{len(failed)} records failed to decode, e.g. {failed[:3]}")
    return X, kept


def _arrays(X, records):
    return (np.asarray(X, dtype=np.float32).reshape(-1, 2, 64, 157),
            np.asarray([r["label"] for r in records], dtype=np.float32).reshape(-1, HEADS),
            np.asarray([r["mask"] for r in records], dtype=np.float32).reshape(-1, HEADS),
            np.asarray([r["group"] for r in records], dtype=str),
            np.asarray([r["id"] for r in records], dtype=str))


def prepare(input_root: Path, out: Path, snapshot_dir: Path | None = None, quick: bool = False) -> dict:
    from dxai import heart as H

    c = contract("heart")
    out.mkdir(parents=True, exist_ok=True)
    versions, results = common.check_sources(input_root, c)

    records = physionet_records(input_root / PHYSIONET) + circor_records(input_root / CIRCOR)
    labels = np.asarray([r["label"] for r in records], dtype=np.float32)
    masks = np.asarray([r["mask"] for r in records], dtype=np.float32)
    groups = [r["group"] for r in records]
    results.append(checks.check_labels(labels[:, 0].astype(int), c["classes"]))
    results.append(checks.check_counts(labels[:, 0].astype(int), c["classes"], c["expected_counts"],
                                       [g for g in groups if g.startswith("circor_")]))
    if not ((labels == 0) | (labels == 1)).all() or not ((masks == 0) | (masks == 1)).all():
        raise checks.ContractError("D2: heart labels and masks must be 0 or 1")

    split = c["split"]
    tr_i, va_i, te_i = H.stratified_split(labels, split["train"], split["val"], seed=split["seed"], group_ids=groups)
    if quick:  # cheap end-to-end check: a few hundred records, same code path
        rng = np.random.RandomState(0)
        tr_i, va_i, te_i = (np.sort(rng.choice(ix, min(n, len(ix)), replace=False))
                            for ix, n in ((tr_i, 240), (va_i, 80), (te_i, 80)))
    log(f"records: train {len(tr_i)}, val {len(va_i)}, test {len(te_i)}")

    feedback, fb_skipped = load_feedback(snapshot_dir)
    parts, wanted, decoded = {}, 0, 0
    for name, chosen in (("train", [records[i] for i in tr_i] + feedback["train"]),
                         ("val", [records[i] for i in va_i]),
                         ("test", [records[i] for i in te_i]),
                         ("field_test", feedback["field_test"])):
        X, kept = _decode_all(chosen)
        wanted, decoded = wanted + len(chosen), decoded + len(kept)
        parts[name] = (_arrays(X, kept), kept)
    results.append(checks.check_decoded(decoded, wanted))

    split_groups = {k: sorted(set(v[0][3].tolist())) for k, v in parts.items()}
    results.append(checks.check_disjoint_groups(split_groups))
    if not quick:
        results.append(checks.check_min_per_class(
            {k: parts[k][0][1][:, 0].astype(int) for k in ("val", "test")}, c["classes"],
            c["min_per_class_in_val_and_test"]))

    for name, ((X, y, m, g, i), _) in parts.items():
        np.savez(out / f"{name}.npz", X=X, y=y, mask=m, groups=g, ids=i)
    write_json(out / "splits.json", {"by": "patient for CirCor, recording for PhysioNet (app exams: examId)",
                                     "seed": split["seed"], **split_groups})
    card = {
        "modality": "heart",
        "contract_version": c["contract_version"],
        "quick": quick,
        "sources": {**versions, **({"app_feedback": snapshot_dir.name} if snapshot_dir else {})},
        "not_included": {"yaseen_2018": "in baseline-1's training data, not in S3"},
        "preprocessing_note": f"signal capped at 40000 samples, zero-padded to {STFT_SAMPLES} for "
                              f"{TIME_FRAMES} STFT frames (the library gives 153)",
        "feedback_skipped": fb_skipped,
        "heads": H.HEART_HEAD_NAMES,
        "counts": {name: {"records": int(len(y)),
                          **{f"{head}_positive": int(((y[:, h] > 0.5) & (m[:, h] > 0)).sum())
                             for h, head in enumerate(H.HEART_HEAD_NAMES)},
                          **{f"{head}_labelled": int((m[:, h] > 0).sum()) for h, head in enumerate(H.HEART_HEAD_NAMES)},
                          "by_source": {s: sum(1 for r in kept if r["source"] == s)
                                        for s in sorted({r["source"] for r in kept})}}
                   for name, ((X, y, m, g, _), kept) in parts.items()},
        "groups": {name: len(g) for name, g in split_groups.items()},
        "checks": results,
    }
    write_json(out / "data_card.json", card)
    for line in results:
        log(line)
    return card
