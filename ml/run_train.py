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
    ap.add_argument("--modality", required=True, choices=["lung"])
    ap.add_argument("--max-epochs", type=int, default=120)
    ap.add_argument("--quick", default="false")
    ap.add_argument("--data", type=Path, default=Path(os.environ.get("SM_CHANNEL_DATA", "build/prepared")))
    ap.add_argument("--model-dir", type=Path, default=Path(os.environ.get("SM_MODEL_DIR", "build/model")))
    args, _ = ap.parse_known_args()

    from training import lung
    lung.train(args.data, args.model_dir, max_epochs=args.max_epochs, quick=args.quick.lower() == "true")


if __name__ == "__main__":
    main()
