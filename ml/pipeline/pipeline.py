"""Build, upsert and start the training pipeline of one modality (docs/architecture.md §5, §6).

    python ml/pipeline/pipeline.py dry-run  --modality lung           # print the definition
    python ml/pipeline/pipeline.py upsert   --modality lung           # create/update at HEAD
    python ml/pipeline/pipeline.py start    --modality lung --quick   # start an execution
    python ml/pipeline/pipeline.py run      --modality lung --quick   # upsert + start
    python ml/pipeline/pipeline.py describe --modality lung           # recent executions and steps

Training uses spot instances. When spot has no capacity, `run --on-demand` upserts a definition that
trains on-demand and starts it; an execution keeps the definition it started with, so `upsert` (without
--on-demand) straight afterwards puts the pipeline back on spot without affecting that run.

Prepare -> Train -> Evaluate -> Register. Every job runs as the MLEngineer role. The code the jobs run
is `git archive HEAD ml/`, uploaded to s3://<artifacts>/code/<git-sha>/, and the pipeline is tagged
with that SHA: the pipeline runs whatever was last upserted, so `upsert` and `start` refuse a dirty
working tree unless --allow-dirty is given (then the code label is <sha>-dirty).

Needs the SageMaker Python SDK v2 (`pip install -r ml/requirements-local.txt "sagemaker>=2.250,<3"`)
and credentials that may pass the MLEngineer role (AWS_PROFILE=group-tf).
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ML_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_ROOT.parent
sys.path.insert(0, str(ML_ROOT))
os.environ.setdefault("SAGEMAKER_SUPPRESS_V2_WARNING", "1")

from pipeline import config  # noqa: E402

ENTRY_FILES = ("run_prepare.py", "run_train.py", "run_evaluate.py", "run_register.py")


# ---------------------------------------------------------------- code version

def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=True, capture_output=True,
                          text=True).stdout.strip()


def code_version() -> tuple:
    """(label, dirty): the HEAD SHA, with -dirty when ml/ has uncommitted changes."""
    sha = git("rev-parse", "--short=12", "HEAD")
    dirty = bool(git("status", "--porcelain", "--", "ml"))
    return (f"{sha}-dirty" if dirty else sha), dirty


def stage_code(dirty: bool) -> Path:
    """A copy of ml/ to upload: the committed tree, or the working tree when dirty."""
    out = Path(tempfile.mkdtemp(prefix="ml-code-"))
    if dirty:
        shutil.copytree(ML_ROOT, out / "ml", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        blob = subprocess.run(["git", "archive", "--format=tar", "HEAD", "ml"], cwd=REPO_ROOT,
                              check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            tar.extractall(out, filter="data")
    staged = out / "ml"
    missing = [f for f in ENTRY_FILES if not (staged / f).exists()]
    if missing:
        sys.exit(f"{missing} not in the staged code: commit them first")
    return staged


# ---------------------------------------------------------------- definition

def build(modality: str, code_label: str, source_dir: Path, boto_session, spot: bool = True):
    from sagemaker.inputs import TrainingInput
    from sagemaker.processing import ProcessingInput, ProcessingOutput
    from sagemaker.pytorch import PyTorch
    from sagemaker.pytorch.processing import PyTorchProcessor
    from sagemaker import image_uris
    from sagemaker.workflow.execution_variables import ExecutionVariables
    from sagemaker.workflow.functions import Join
    from sagemaker.workflow.parameters import ParameterFloat, ParameterInteger, ParameterString
    from sagemaker.workflow.pipeline import Pipeline
    from sagemaker.workflow.pipeline_context import PipelineSession
    from sagemaker.workflow.steps import ProcessingStep, TrainingStep

    spec = config.MODALITIES[modality]
    account = config.Account(boto_session.client("sts").get_caller_identity()["Account"],
                             boto_session.region_name)
    kms_key = boto_session.client("kms").describe_key(KeyId=account.kms_alias)["KeyMetadata"]["Arn"]
    code_uri = f"s3://{account.artifacts_bucket}/code/{code_label}"
    # The MLEngineer role cannot read the SDK's default bucket, so everything the SDK uploads goes
    # under code/<label>/ in the artifacts bucket.
    session = PipelineSession(boto_session=boto_session, default_bucket=account.artifacts_bucket,
                              default_bucket_prefix=f"code/{code_label}")

    quick = ParameterString("Quick", default_value="false", enum_values=["true", "false"])
    max_epochs = ParameterInteger("MaxEpochs", default_value=spec.max_epochs)
    min_improvement = ParameterFloat("MinImprovement", default_value=0.0)
    bootstrap_samples = ParameterInteger("BootstrapSamples", default_value=1000)
    feedback_uri = ParameterString("FeedbackSnapshotUri", default_value="")
    train_instance = ParameterString("TrainInstanceType", default_value=config.TRAIN_INSTANCE)
    parameters = [quick, max_epochs, min_improvement, bootstrap_samples, feedback_uri, train_instance]

    exec_id = ExecutionVariables.PIPELINE_EXECUTION_ID
    run_uri = Join(on="/", values=[f"s3://{account.artifacts_bucket}/models/{modality}/runs", exec_id])
    processed_uri = Join(on="/", values=[f"s3://{account.data_bucket}/processed/{modality}", exec_id,
                                         "prepared"])
    evaluation_uri = Join(on="/", values=[run_uri, "evaluation"])
    env = {"DXAI_GIT_SHA": code_label, "MPLBACKEND": "Agg", "PYTHONUNBUFFERED": "1",
           "AWS_DEFAULT_REGION": account.region}

    def processor(instance: str, job: str) -> PyTorchProcessor:
        return PyTorchProcessor(
            framework_version=config.PYTORCH_VERSION, py_version=config.PY_VERSION,
            role=account.role_arn, instance_count=1, instance_type=instance,
            base_job_name=f"{modality}-{job}", sagemaker_session=session, env=env,
            output_kms_key=kms_key, code_location=code_uri, max_runtime_in_seconds=3 * 3600)

    # 1. Prepare: contract checks, splits, arrays, per-sample Feature Store records ----------------
    prepare = ProcessingStep("Prepare", step_args=processor(config.PREPARE_INSTANCE, "prepare").run(
        code="run_prepare.py", source_dir=str(source_dir),
        inputs=[ProcessingInput(source=f"s3://{account.data_bucket}/datasets/{modality}/{name}/",
                                destination=f"/opt/ml/processing/input/{name}", input_name=name)
                for name in spec.datasets],
        outputs=[ProcessingOutput(output_name="prepared", source="/opt/ml/processing/prepared",
                                  destination=processed_uri)],
        arguments=["--modality", modality, *spec.prepare_args, "--output", "/opt/ml/processing/prepared",
                   Join(on="", values=["--feedback-uri=", feedback_uri]), "--quick", quick,
                   "--region", account.region, "--feature-group", config.feature_group(modality),
                   "--execution-id", exec_id],
    ))

    # 2. Train (GPU, spot unless built with spot=False) -------------------------------------------
    # Spot cannot be a pipeline parameter, so on-demand is a different definition (upsert --on-demand).
    estimator = PyTorch(
        entry_point="run_train.py", source_dir=str(source_dir),
        framework_version=config.PYTORCH_VERSION, py_version=config.PY_VERSION,
        role=account.role_arn, instance_count=1, instance_type=train_instance,
        use_spot_instances=spot, max_run=config.MAX_RUN_SECONDS,
        max_wait=config.MAX_WAIT_SECONDS if spot else None,
        output_path=run_uri, code_location=code_uri, output_kms_key=kms_key,
        base_job_name=f"{modality}-train", sagemaker_session=session, environment=env,
        hyperparameters={"modality": modality, "max-epochs": max_epochs, "quick": quick},
        metric_definitions=config.METRIC_DEFINITIONS,
        disable_profiler=True, debugger_hook_config=False,
    )
    prepared = prepare.properties.ProcessingOutputConfig.Outputs["prepared"].S3Output.S3Uri
    channels = {"data": TrainingInput(prepared)}
    if spec.images:
        channels.update({name: TrainingInput(f"s3://{account.data_bucket}/datasets/{modality}/{name}/")
                         for name in spec.datasets})
        channels["pretrained"] = TrainingInput(f"s3://{account.artifacts_bucket}/{config.PRETRAINED_PREFIX}")
    train = TrainingStep("Train", step_args=estimator.fit(channels))
    model_uri = train.properties.ModelArtifacts.S3ModelArtifacts

    # 3. Evaluate: candidate vs champion ONNX, gate decision -> evaluation.json ---------------------
    evaluate = ProcessingStep("Evaluate", step_args=processor(config.EVALUATE_INSTANCE, "evaluate").run(
        code="run_evaluate.py", source_dir=str(source_dir),
        inputs=[ProcessingInput(source=model_uri, destination="/opt/ml/processing/model", input_name="model"),
                ProcessingInput(source=prepared, destination="/opt/ml/processing/data", input_name="data"),
                *[ProcessingInput(source=f"s3://{account.data_bucket}/datasets/{modality}/{name}/",
                                  destination=f"/opt/ml/processing/images/{name}", input_name=f"images-{name}")
                  for name in (spec.datasets if spec.images else ())]],
        outputs=[ProcessingOutput(output_name="evaluation", source="/opt/ml/processing/evaluation",
                                  destination=evaluation_uri)],
        arguments=["--modality", modality, "--model", "/opt/ml/processing/model",
                   "--data", "/opt/ml/processing/data", "--output", "/opt/ml/processing/evaluation",
                   "--model-group", config.model_group(modality), "--quick", quick,
                   "--min-improvement", min_improvement.to_string(),
                   "--bootstrap-samples", bootstrap_samples.to_string(), "--region", account.region,
                   *(["--images", "/opt/ml/processing/images"] if spec.images else [])],
    ))

    # 4. Register: PendingManualApproval if the gate passed; nothing (step still succeeds) if not ----
    inference_image = image_uris.retrieve("pytorch", account.region, version=config.INFERENCE_VERSION,
                                          py_version=config.PY_VERSION, instance_type="ml.m5.large",
                                          image_scope="inference")
    training_image = image_uris.retrieve("pytorch", account.region, version=config.PYTORCH_VERSION,
                                         py_version=config.PY_VERSION, instance_type=config.TRAIN_INSTANCE,
                                         image_scope="training")
    evaluation_dir = evaluate.properties.ProcessingOutputConfig.Outputs["evaluation"].S3Output.S3Uri
    register = ProcessingStep("Register", step_args=processor(config.REGISTER_INSTANCE, "register").run(
        code="run_register.py", source_dir=str(source_dir),
        inputs=[ProcessingInput(source=evaluation_dir, destination="/opt/ml/processing/evaluation",
                                input_name="evaluation")],
        arguments=["--modality", modality, "--evaluation", "/opt/ml/processing/evaluation/evaluation.json",
                   "--evaluation-uri", Join(on="/", values=[evaluation_dir, "evaluation.json"]),
                   "--model-uri", model_uri, "--model-group", config.model_group(modality),
                   "--image-uri", inference_image, "--training-image", training_image,
                   "--execution-arn", ExecutionVariables.PIPELINE_EXECUTION_ARN,
                   "--git-sha", code_label, "--region", account.region,
                   "--feature-group", config.feature_group(modality)],
    ))

    return Pipeline(name=config.pipeline_name(modality), parameters=parameters,
                    steps=[prepare, train, evaluate, register], sagemaker_session=session), account


# ---------------------------------------------------------------- commands

def boto(region: str):
    import boto3
    return boto3.Session(region_name=region)


def pipeline_tag(sm, account_id: str, region: str, modality: str):
    arn = f"arn:aws:sagemaker:{region}:{account_id}:pipeline/{config.pipeline_name(modality)}"
    try:
        tags = sm.list_tags(ResourceArn=arn)["Tags"]
    except sm.exceptions.ResourceNotFound:
        return None
    return next((t["Value"] for t in tags if t["Key"] == "git_sha"), None)


def cmd_upsert(args, session) -> None:
    label, dirty = code_version()
    if dirty and not args.allow_dirty and not args.dry_run:
        sys.exit("ml/ has uncommitted changes: commit them, or pass --allow-dirty")
    pipeline, account = build(args.modality, label, stage_code(dirty), session, spot=not args.on_demand)
    capacity = "on-demand" if args.on_demand else "spot"
    definition = json.loads(pipeline.definition())
    if args.dry_run:
        out = Path(args.out or REPO_ROOT / "build" / f"pipeline-{args.modality}.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(definition, indent=2) + "\n", encoding="utf-8")
        print(f"definition at {label} written to {out}")
        print("parameters: " + ", ".join(f"{p['Name']}={p.get('DefaultValue', '')!r}" for p in definition["Parameters"]))
        for step in definition["Steps"]:
            print(f"  {step['Name']:<9} {step['Type']:<10} role={step['Arguments'].get('RoleArn')}")
        return
    response = pipeline.upsert(role_arn=account.role_arn,
                               description=f"{args.modality} training pipeline at {label} ({capacity})",
                               tags=[{"Key": "git_sha", "Value": label}, {"Key": "modality", "Value": args.modality},
                                     {"Key": "train_capacity", "Value": capacity}])
    session.client("sagemaker").add_tags(ResourceArn=response["PipelineArn"],
                                         Tags=[{"Key": "git_sha", "Value": label},
                                               {"Key": "train_capacity", "Value": capacity}])
    print(f"upserted {response['PipelineArn']} at {label} ({capacity} training)")


def cmd_start(args, session) -> None:
    sm = session.client("sagemaker")
    account_id = session.client("sts").get_caller_identity()["Account"]
    label, dirty = code_version()
    tagged = pipeline_tag(sm, account_id, session.region_name, args.modality)
    if tagged is None:
        sys.exit(f"no pipeline {config.pipeline_name(args.modality)}: run upsert first")
    if tagged != label and not args.allow_dirty:
        sys.exit(f"pipeline is at {tagged}, working tree is {label}: upsert first (or --allow-dirty)")
    params = {"Quick": "true" if args.quick else "false"}
    if args.max_epochs is not None:
        params["MaxEpochs"] = str(args.max_epochs)
    if args.feedback_uri:
        params["FeedbackSnapshotUri"] = args.feedback_uri
    if args.min_improvement is not None:
        params["MinImprovement"] = str(args.min_improvement)
    if args.train_instance:
        params["TrainInstanceType"] = args.train_instance
    response = sm.start_pipeline_execution(
        PipelineName=config.pipeline_name(args.modality),
        PipelineExecutionDisplayName=f"{'quick' if args.quick else 'full'}-{label}"[:82],
        PipelineExecutionDescription=f"started by pipeline.py at {label}",
        PipelineParameters=[{"Name": k, "Value": v} for k, v in params.items()],
    )
    print(f"started {response['PipelineExecutionArn']} with {params}")


def cmd_describe(args, session) -> None:
    sm = session.client("sagemaker")
    executions = sm.list_pipeline_executions(PipelineName=config.pipeline_name(args.modality),
                                             SortBy="CreationTime", SortOrder="Descending",
                                             MaxResults=args.limit)["PipelineExecutionSummaries"]
    for ex in executions:
        print(f"{ex['StartTime']:%Y-%m-%d %H:%M}  {ex['PipelineExecutionStatus']:<10} "
              f"{ex.get('PipelineExecutionDisplayName', '')}  {ex['PipelineExecutionArn']}")
        steps = sm.list_pipeline_execution_steps(PipelineExecutionArn=ex["PipelineExecutionArn"],
                                                 SortOrder="Ascending")["PipelineExecutionSteps"]
        for step in steps:
            reason = f"  {step['FailureReason'][:300]}" if step.get("FailureReason") else ""
            print(f"    {step['StepName']:<9} {step['StepStatus']}{reason}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["dry-run", "upsert", "start", "run", "describe"])
    ap.add_argument("--modality", required=True, choices=sorted(config.MODALITIES))
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", config.REGION))
    ap.add_argument("--allow-dirty", action="store_true")
    ap.add_argument("--quick", action="store_true", help="start: Quick=true (evaluated, never registered)")
    ap.add_argument("--on-demand", action="store_true",
                    help="upsert: train on on-demand instead of spot (for when spot has no capacity); "
                         "upsert again without it afterwards, since the retrain trigger runs whatever was upserted")
    ap.add_argument("--max-epochs", type=int)
    ap.add_argument("--feedback-uri", default="")
    ap.add_argument("--min-improvement", type=float)
    ap.add_argument("--train-instance", help=f"start: TrainInstanceType (default {config.TRAIN_INSTANCE})")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--out", help="dry-run: where to write the definition (default build/pipeline-<m>.json)")
    args = ap.parse_args()
    args.dry_run = args.command == "dry-run"
    session = boto(args.region)
    if args.command in ("dry-run", "upsert", "run"):
        cmd_upsert(args, session)
    if args.command in ("start", "run"):
        cmd_start(args, session)
    if args.command == "describe":
        cmd_describe(args, session)


if __name__ == "__main__":
    main()
