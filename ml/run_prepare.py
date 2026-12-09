"""Pipeline step 1, Prepare (SageMaker Processing). Also runs locally:

    python ml/run_prepare.py --modality lung --input data/icbhi_2017 --output build/lung/prepared --quick true
    python ml/run_prepare.py --modality heart --input data --output build/heart/prepared --quick true

--input is the dataset folder for lung, and the folder holding the dataset folders for heart, ear
and skin (challenge-2016 + circor_2022, ear_chile + ear_ocasd, ham10000).
"""
import argparse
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
    args = ap.parse_args()
    quick = args.quick.lower() == "true"

    snapshot = None
    if args.feedback_uri.strip():
        import boto3
        snapshot = Path(tempfile.mkdtemp(prefix="feedback-")) / args.feedback_uri.rstrip("/").rsplit("/", 1)[-1]
        files = download_prefix(boto3.client("s3", region_name=args.region), args.feedback_uri, snapshot)
        log(f"feedback snapshot {args.feedback_uri}: {len(files)} files")

    try:
        card = prepare(args.modality)(args.input, args.output, snapshot, quick)
    except ContractError as err:
        fail(f"data contract: {err}")
    log(f"prepared: {card['counts']}")


if __name__ == "__main__":
    main()
