"""Pipeline step 2, Train (SageMaker Training; hyperparameters arrive as --name value). Also runs locally:

    python ml/run_train.py --modality lung --data build/lung/prepared --model-dir build/lung/model --quick true
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", required=True, choices=["lung", "heart", "ear", "skin"])
    ap.add_argument("--max-epochs", type=int, default=None, help="default: the modality's own")
    ap.add_argument("--quick", default="false")
    ap.add_argument("--data", type=Path, default=Path(os.environ.get("SM_CHANNEL_DATA", "build/prepared")))
    ap.add_argument("--model-dir", type=Path, default=Path(os.environ.get("SM_MODEL_DIR", "build/model")))
    # ear/skin: dataset folders are channels next to "data" (/opt/ml/input/data/<name>), or data/ locally
    ap.add_argument("--images", type=Path, default=Path(os.environ["SM_CHANNEL_DATA"]).parent
                    if "SM_CHANNEL_DATA" in os.environ else Path("data"))
    args, _ = ap.parse_known_args()

    pretrained = os.environ.get("SM_CHANNEL_PRETRAINED")
    if pretrained and not os.environ.get("DXAI_PRETRAINED_PATH"):
        weights = sorted(Path(pretrained).glob("*.pth"))
        if weights:
            os.environ["DXAI_PRETRAINED_PATH"] = str(weights[0])

    kwargs = {"quick": args.quick.lower() == "true"}
    if args.max_epochs is not None:
        kwargs["max_epochs"] = args.max_epochs
    if args.modality in ("ear", "skin"):
        from training import images
        images.train(args.modality, args.data, args.model_dir, images_root=args.images, **kwargs)
    else:
        import importlib
        importlib.import_module(f"training.{args.modality}").train(args.data, args.model_dir, **kwargs)


if __name__ == "__main__":
    main()
