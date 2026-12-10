"""Pipeline step 3, Evaluate (SageMaker Processing). Also runs locally:

    python ml/run_evaluate.py --modality lung --model build/lung/model --data build/lung/prepared \
        --output build/lung/evaluation --model-group ai-for-life-dev-lung --quick true
"""
import argparse
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mlcommon import log, write_json  # noqa: E402


def _model_dir(path: Path) -> Path:
    """A folder of model files, or a folder holding SageMaker's model.tar.gz."""
    archive = path / "model.tar.gz" if path.is_dir() else path
    if not archive.exists():
        return path
    out = Path(tempfile.mkdtemp(prefix="candidate-"))
    with tarfile.open(archive, "r:*") as tar:
        for member in tar.getmembers():
            name = member.name.removeprefix("./")
            if member.isreg() and "/" not in name and ".." not in name:
                (out / name).write_bytes(tar.extractfile(member).read())
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", required=True, choices=["lung", "heart", "ear", "skin"])
    ap.add_argument("--model", required=True, type=Path)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--model-group", required=True)
    ap.add_argument("--quick", default="false")
    ap.add_argument("--min-improvement", type=float, default=0.0)
    ap.add_argument("--bootstrap-samples", type=int, default=1000)
    ap.add_argument("--region", default=None)
    ap.add_argument("--no-champion", action="store_true", help="local runs without AWS access")
    ap.add_argument("--images", type=Path, default=None, help="ear/skin: folder holding the dataset folders")
    args = ap.parse_args()

    from evaluation import champion
    champion_dir = champion_info = None
    if not args.no_champion:
        import boto3
        session = boto3.Session(region_name=args.region)
        package = champion.find(session.client("sagemaker"), args.model_group)
        if package is not None:
            champion_info = champion.summary(package)
            champion_dir = champion.fetch(session.client("s3"), package, Path(tempfile.mkdtemp(prefix="champion-")))
            log(f"champion: {champion_info['arn']} (release {champion_info['release_version']})")
        else:
            log("no champion: first model of this modality")

    kwargs = dict(quick=args.quick.lower() == "true", min_improvement=args.min_improvement,
                  samples=args.bootstrap_samples)
    model_dir = _model_dir(args.model)
    if args.modality in ("ear", "skin"):
        from evaluation import images
        result = images.evaluate(args.modality, model_dir, args.data, champion_dir, champion_info,
                                 images_root=args.images, **kwargs)
    else:
        import importlib
        module = importlib.import_module(f"evaluation.{args.modality}")
        result = module.evaluate(model_dir, args.data, champion_dir, champion_info, **kwargs)
    write_json(args.output / "evaluation.json", result)
    log(f"wrote {args.output / 'evaluation.json'}")


if __name__ == "__main__":
    main()
