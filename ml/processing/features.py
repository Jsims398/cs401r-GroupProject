"""Per-sample features for the SageMaker Feature Store (docs/architecture.md §16).

After Prepare has written its outputs, `records` reads them back and makes one record per sample:
who it is (sample ID, patient/lesion/exam group, source dataset and its version), where it went
(split, label), which run made it (pipeline execution, code version), and a few quality features
that show whether app data looks like the data the model was trained on (loudness and spectrum
for audio, size, colour, contrast and sharpness for images).

The records go to features.csv in the prepared output and, in the pipeline, to the offline store
of the modality's feature group (`ingest`). The feature names and types come from
ml/contracts/features.json, which Terraform also reads to create the feature groups.
"""
import csv
import datetime as dt
import json
from pathlib import Path

import numpy as np

from mlcommon import CONTRACTS, log

SPEC_PATH = CONTRACTS / "features.json"
APP_SOURCE = "app_feedback"
SPLITS = ("train", "val", "test", "field_test")


def spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def definitions(modality: str) -> list:
    """[(name, type)] of the modality's feature group, in order."""
    s = spec()
    return [(name, kind) for name, kind, _ in s["common"] + s[s["kinds"][modality]]]


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- features

def audio_features(x: np.ndarray) -> dict:
    """x: one prepared sample, [2, n_mels, frames] (log-mel normalized per sample, delta)."""
    mel, delta = np.asarray(x[0], dtype=np.float64), np.asarray(x[1], dtype=np.float64)
    band = max(1, mel.shape[0] // 4)
    p05, p95 = np.percentile(mel, [5, 95])
    weights = np.exp(mel - mel.max(axis=0, keepdims=True))          # per frame, numerically safe
    centroid = (np.arange(mel.shape[0])[:, None] * weights).sum(axis=0) / weights.sum(axis=0)
    frame_mean = mel.mean(axis=0)
    return {
        "spectral_centroid": float(centroid.mean()),
        "active_frame_fraction": float((frame_mean > frame_mean.mean()).mean()),
        "mel_p05": float(p05),
        "mel_p95": float(p95),
        "low_band_mean": float(mel[:band].mean()),
        "high_band_mean": float(mel[-band:].mean()),
        "frame_energy_std": float(mel.mean(axis=0).std()),
        "delta_abs_mean": float(np.abs(delta).mean()),
    }


def image_features(path: Path) -> dict:
    from PIL import Image
    with Image.open(path) as im:
        width, height = im.size
        rgb = im.convert("RGB")
        scale = 256 / max(width, height)
        if scale < 1:
            rgb = rgb.resize((max(1, round(width * scale)), max(1, round(height * scale))))
        pixels = np.asarray(rgb, dtype=np.float64)
    grey = pixels @ np.array([0.299, 0.587, 0.114])
    if min(grey.shape) >= 3:
        lap = (4 * grey[1:-1, 1:-1] - grey[:-2, 1:-1] - grey[2:, 1:-1] - grey[1:-1, :-2] - grey[1:-1, 2:])
        sharpness = float(lap.var())
    else:
        sharpness = 0.0
    means = pixels.reshape(-1, 3).mean(axis=0)
    return {
        "width": int(width),
        "height": int(height),
        "file_bytes": int(Path(path).stat().st_size),
        "mean_red": float(means[0]),
        "mean_green": float(means[1]),
        "mean_blue": float(means[2]),
        "brightness_std": float(grey.std()),
        "sharpness": sharpness,
    }


# ---------------------------------------------------------------- records

def _source(sample_id: str) -> str:
    return sample_id.split("/", 1)[0]


def _base(modality: str, card: dict, run: dict, sample_id: str, group: str, split: str,
          label: str, label_index: int) -> dict:
    source = _source(sample_id)
    return {
        "sample_id": sample_id,
        "event_time": run["event_time"],
        "modality": modality,
        "source": source,
        "source_version": str(card.get("sources", {}).get(source, "")),
        "group_id": group,
        "split": split,
        "label": label,
        "label_index": int(label_index),
        "pipeline_execution_id": run.get("execution_id") or "local",
        "code_version": run.get("code_version") or "unknown",
        "quick": int(bool(card.get("quick"))),
    }


def _audio_records(modality: str, prepared: Path, card: dict, classes: list, run: dict) -> list:
    out = []
    for split in SPLITS:
        path = prepared / f"{split}.npz"
        if not path.exists():
            continue
        data = np.load(path)
        if "ids" not in data.files:
            raise ValueError(f"{path.name} has no sample ids: re-run Prepare")
        # An NpzFile reads (and decompresses) the whole array on every data["X"] access: load each once.
        X, y, groups = data["X"], data["y"], data["groups"]
        for i, sample_id in enumerate(data["ids"].tolist()):
            # heart: y is [N, 3] heads; the class is the audible_abnormal head
            index = int(y[i][0] > 0.5) if y.ndim == 2 else int(y[i])
            record = _base(modality, card, run, sample_id, str(groups[i]), split, classes[index], index)
            record.update(audio_features(X[i]))
            out.append(record)
    return out


def _image_records(modality: str, prepared: Path, images_root: Path, card: dict, run: dict) -> list:
    out = []
    with open(prepared / "manifest.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for n, row in enumerate(rows):
        if row["root"] == "datasets":
            sample_id, path = row["path"], images_root / row["path"]
        else:  # prepared/app/<examId>/<file>
            sample_id, path = f"{APP_SOURCE}/{row['path'].split('/')[1]}", prepared / row["path"]
        record = _base(modality, card, run, sample_id, row["group"], row["split"], row["class"], int(row["label"]))
        record.update(image_features(path))
        out.append(record)
        if (n + 1) % 2000 == 0:
            log(f"image features {n + 1}/{len(rows)}")
    return out


def records(modality: str, prepared: Path, images_root: Path | None, run: dict) -> list:
    """One record per prepared sample. run: event_time, execution_id, code_version."""
    from mlcommon import contract
    prepared = Path(prepared)
    card = json.loads((prepared / "data_card.json").read_text(encoding="utf-8"))
    if spec()["kinds"][modality] == "audio":
        return _audio_records(modality, prepared, card, contract(modality)["classes"], run)
    return _image_records(modality, prepared, Path(images_root), card, run)


def check(modality: str, rows: list) -> None:
    """Every record has exactly the feature group's features, and IDs are unique."""
    names = [name for name, _ in definitions(modality)]
    for row in rows[:1] + rows[-1:]:
        if list(row) != names:
            raise ValueError(f"record features {list(row)} differ from features.json {names}")
    ids = [r["sample_id"] for r in rows]
    if len(set(ids)) != len(ids):
        dupes = sorted({i for i in ids if ids.count(i) > 1})[:5]
        raise ValueError(f"duplicate sample ids, e.g. {dupes}")


def write_csv(rows: list, path: Path) -> None:
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------- ingestion

def to_record(row: dict) -> list:
    """Feature Store PutRecord format. Empty strings are left out (the feature is then missing)."""
    out = []
    for name, value in row.items():
        if isinstance(value, float):
            text = repr(value) if np.isfinite(value) else ""
        else:
            text = str(value)
        if text != "":
            out.append({"FeatureName": name, "ValueAsString": text})
    return out


def ingest(rows: list, feature_group: str, region: str | None, workers: int = 8) -> dict:
    """PutRecord every row into the feature group's offline store. Returns {written, failed, errors}."""
    from concurrent.futures import ThreadPoolExecutor

    import boto3
    from botocore.config import Config

    client = boto3.client("sagemaker-featurestore-runtime", region_name=region,
                          config=Config(retries={"max_attempts": 10, "mode": "adaptive"},
                                        max_pool_connections=workers * 2))

    def put(row):
        try:
            client.put_record(FeatureGroupName=feature_group, Record=to_record(row), TargetStores=["OfflineStore"])
            return None
        except Exception as err:  # counted and reported; the caller decides
            return f"{row['sample_id']}: {err}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        errors = [e for e in pool.map(put, rows) if e]
    return {"written": len(rows) - len(errors), "failed": len(errors), "errors": errors[:5]}
