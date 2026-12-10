"""Names, images and per-modality settings for the training pipelines (docs/architecture.md §6).

Everything account-specific is derived from the account id, so the same code works in any account
that has the dev stack (buckets, KMS alias, MLEngineer role, model package groups).
"""
from dataclasses import dataclass, field

PROJECT = "ai-for-life"
ENVIRONMENT = "dev"
PREFIX = f"{PROJECT}-{ENVIRONMENT}"
REGION = "us-east-2"

PYTORCH_VERSION = "2.8.0"
PY_VERSION = "py312"
# Recorded on the model package only (the app runs the ONNX itself; nothing is deployed to an
# endpoint). 2.6.0 is the newest PyTorch inference image this SDK knows, the one the baselines use.
INFERENCE_VERSION = "2.6.0"

PREPARE_INSTANCE = "ml.t3.xlarge"     # quota 2
EVALUATE_INSTANCE = "ml.t3.xlarge"
REGISTER_INSTANCE = "ml.t3.medium"    # quota 4
TRAIN_INSTANCE = "ml.g6.xlarge"       # quota 1 (spot and on-demand)
MAX_RUN_SECONDS = 4 * 3600
MAX_WAIT_SECONDS = 8 * 3600

METRIC_DEFINITIONS = [
    {"Name": name, "Regex": rf"metric: {name}=([-+0-9.eE]+)"}
    for name in ("train_loss", "val_loss", "best_epoch")
]


@dataclass(frozen=True)
class Modality:
    name: str
    # Dataset folders under s3://<data>/datasets/<modality>/, each mounted at
    # /opt/ml/processing/input/<folder> in Prepare.
    datasets: tuple
    prepare_args: tuple = ("--input", "/opt/ml/processing/input")
    max_epochs: int = 100
    # Image modalities read the images themselves in Train and Evaluate (C7): each dataset folder
    # becomes a training channel next to "data", plus a "pretrained" channel with the ImageNet weights.
    images: bool = False
    hyperparameters: dict = field(default_factory=dict)


MODALITIES = {
    "lung": Modality(
        name="lung",
        datasets=("icbhi_2017",),
        prepare_args=("--input", "/opt/ml/processing/input/icbhi_2017"),
        max_epochs=120,
    ),
    "heart": Modality(name="heart", datasets=("challenge-2016", "circor_2022"), max_epochs=120),
    "ear": Modality(name="ear", datasets=("ear_chile", "ear_ocasd"), max_epochs=60, images=True),
    "skin": Modality(name="skin", datasets=("ham10000",), max_epochs=60, images=True),
}

PRETRAINED_PREFIX = "code/pretrained/"   # mobilenet_v3_small-047dcff4.pth, staged by scripts/stage-pretrained.sh


@dataclass(frozen=True)
class Account:
    account_id: str
    region: str = REGION

    @property
    def data_bucket(self) -> str:
        return f"{PREFIX}-data-{self.account_id}"

    @property
    def artifacts_bucket(self) -> str:
        return f"{PREFIX}-artifacts-{self.account_id}"

    @property
    def role_arn(self) -> str:
        return f"arn:aws:iam::{self.account_id}:role/{PREFIX}-MLEngineer"

    @property
    def kms_alias(self) -> str:
        return f"alias/{PREFIX}"


def pipeline_name(modality: str) -> str:
    return f"{PREFIX}-{modality}"


def model_group(modality: str) -> str:
    return f"{PREFIX}-{modality}"


def feature_group(modality: str) -> str:
    """Feature Store group with one record per prepared sample (architecture.md §16)."""
    return f"{PREFIX}-{modality}-samples"
