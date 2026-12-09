"""Pipeline step 1, Prepare (SageMaker Processing). Also runs locally:

    python ml/run_prepare.py --modality lung --input data/icbhi_2017 --output build/lung/prepared --quick
"""
import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlcommon import download_prefix, fail, log  # noqa: E402
from processing.checks import ContractError  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", required=True, choices=["lung"])
    ap.add_argument("--input", required=True, type=Path, help="dataset folder (with _manifest.json)")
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
        from processing import lung
        card = lung.prepare(args.input, args.output, snapshot, quick)
    except ContractError as err:
        fail(f"data contract: {err}")
    log(f"prepared: {card['counts']}")


if __name__ == "__main__":
    main()
