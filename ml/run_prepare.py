"""Pipeline step 1, Prepare (SageMaker Processing). Also runs locally:

    python ml/run_prepare.py --modality lung --input data/icbhi_2017 --output build/lung/prepared --quick true
    python ml/run_prepare.py --modality heart --input data --output build/heart/prepared --quick true

--input is the dataset folder for lung, and the folder holding the dataset folders for heart, ear
and skin (challenge-2016 + circor_2022, ear_chile + ear_ocasd, ham10000).

After the data is prepared, one record per sample goes to features.csv in --output and, when
--feature-group is given (the pipeline gives it), to that feature group's offline store
(architecture.md §16). A record that cannot be written fails the step: the store is how a model is
traced back to its exact training samples.
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlcommon import download_prefix, fail, log  # noqa: E402
from processing.checks import ContractError  # noqa: E402


def prepare(modality: str):
    if modality == "lung":
        from processing import lung
        return lung.prepare
    if modality == "heart":
        from processing import heart
        return heart.prepare
    from processing import images
    return lambda *a: images.prepare(modality, *a)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", required=True, choices=["lung", "heart", "ear", "skin"])
    ap.add_argument("--input", required=True, type=Path, help="dataset folder (lung) or folder of dataset folders")
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--feedback-uri", default="", help="s3:// app_feedback snapshot, or empty")
    ap.add_argument("--quick", default="false")
    ap.add_argument("--region", default=None)
    ap.add_argument("--feature-group", default="", help="Feature Store group for the per-sample records, or empty")
    ap.add_argument("--execution-id", default="", help="pipeline execution ID recorded with every sample")
    args = ap.parse_args()
    quick = args.quick.lower() == "true"

    snapshot = None
    if args.feedback_uri.strip():
        import boto3
        snapshot = Path(tempfile.mkdtemp(prefix="feedback-")) / args.feedback_uri.rstrip("/").rsplit("/", 1)[-1]
        files = download_prefix(boto3.client("s3", region_name=args.region), args.feedback_uri, snapshot)
        log(f"feedback snapshot {args.feedback_uri}: {len(files)} files")

    from processing import features
    run = {"event_time": features.now_iso(), "execution_id": args.execution_id,
           "code_version": os.environ.get("DXAI_GIT_SHA", "")}
    try:
        card = prepare(args.modality)(args.input, args.output, snapshot, quick)
    except ContractError as err:
        fail(f"data contract: {err}")
    log(f"prepared: {card['counts']}")

    # lung's --input is the icbhi_2017 folder itself; image paths are relative to the folder above it
    images_root = args.input if args.modality in ("ear", "skin") else None
    rows = features.records(args.modality, args.output, images_root, run)
    features.check(args.modality, rows)
    features.write_csv(rows, args.output / "features.csv")
    log(f"features: {len(rows)} records in features.csv")
    if args.feature_group:
        result = features.ingest(rows, args.feature_group, args.region)
        log(f"feature store {args.feature_group}: {result['written']} written, {result['failed']} failed")
        if result["failed"]:
            fail(f"feature store: {result['failed']} records not written, e.g. {result['errors']}")


if __name__ == "__main__":
    main()
