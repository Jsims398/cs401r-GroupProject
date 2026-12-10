"""Pipeline step 4, Register (SageMaker Processing).

Quick run: succeeds without registering. Gate failed: the step fails with the reasons (the pipeline
then fails and the alert email says why). Gate passed: model package, PendingManualApproval.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlcommon import fail, log, read_json  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", required=True)
    ap.add_argument("--evaluation", required=True, type=Path)
    ap.add_argument("--evaluation-uri", required=True)
    ap.add_argument("--model-uri", required=True)
    ap.add_argument("--model-group", required=True)
    ap.add_argument("--image-uri", required=True, help="inference image recorded on the package")
    ap.add_argument("--training-image", default="")
    ap.add_argument("--feature-group", default="", help="Feature Store group holding the training samples")
    ap.add_argument("--execution-arn", required=True)
    ap.add_argument("--git-sha", default="unknown")
    ap.add_argument("--region", default=None)
    args = ap.parse_args()

    import boto3
    from pipeline.register import GateFailed, register
    session = boto3.Session(region_name=args.region)
    evaluation = read_json(args.evaluation / "evaluation.json" if args.evaluation.is_dir() else args.evaluation)
    try:
        result = register(session.client("sagemaker"), session.client("s3"), evaluation,
                          modality=args.modality, group=args.model_group, model_uri=args.model_uri,
                          evaluation_uri=args.evaluation_uri, image_uri=args.image_uri,
                          execution_arn=args.execution_arn, git_sha=args.git_sha,
                          training_image=args.training_image,
                          feature_group=args.feature_group)
    except GateFailed as err:
        fail(str(err))
    log(str(result))


if __name__ == "__main__":
    main()
