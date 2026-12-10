"""Shared fakes for the retrain tests: S3 is moto; SageMaker and SNS are small in-memory fakes."""
import io
import json
import tarfile

from botocore.exceptions import ClientError

DATA = "test-data"
ARTIFACTS = "test-artifacts"
PREFIX = "proj-dev"


def not_found(op: str) -> ClientError:
    return ClientError({"Error": {"Code": "ResourceNotFound", "Message": "does not exist"}}, op)


class FakeSageMaker:
    def __init__(self):
        self.pipelines = {}          # name -> list of execution statuses
        self.packages = {}           # arn -> describe dict
        self.started = []
        self.updates = []

    # pipelines
    def describe_pipeline(self, PipelineName):
        if PipelineName not in self.pipelines:
            raise not_found("DescribePipeline")
        return {"PipelineName": PipelineName}

    def list_pipeline_executions(self, PipelineName, **_):
        if PipelineName not in self.pipelines:
            raise not_found("ListPipelineExecutions")
        return {"PipelineExecutionSummaries": [{"PipelineExecutionStatus": s} for s in self.pipelines[PipelineName]]}

    def start_pipeline_execution(self, **kwargs):
        self.started.append(kwargs)
        return {"PipelineExecutionArn": f"arn:aws:sagemaker:us-east-2:1:pipeline/{kwargs['PipelineName']}/execution/x"}

    # registry
    def add_package(self, group, version, status, meta, model_url):
        arn = f"arn:aws:sagemaker:us-east-2:1:model-package/{group}/{version}"
        self.packages[arn] = {
            "ModelPackageArn": arn, "ModelPackageGroupName": group, "ModelPackageVersion": version,
            "ModelApprovalStatus": status, "ModelPackageStatus": "Completed",
            "CustomerMetadataProperties": dict(meta),
            "InferenceSpecification": {"Containers": [{"Image": "img", "ModelDataUrl": model_url}]},
        }
        return arn

    def list_model_packages(self, ModelPackageGroupName, ModelApprovalStatus=None, **_):
        rows = [p for p in self.packages.values() if p["ModelPackageGroupName"] == ModelPackageGroupName
                and (ModelApprovalStatus is None or p["ModelApprovalStatus"] == ModelApprovalStatus)]
        return {"ModelPackageSummaryList": [{"ModelPackageArn": p["ModelPackageArn"]} for p in rows]}

    def describe_model_package(self, ModelPackageName):
        return json.loads(json.dumps(self.packages[ModelPackageName]))

    def update_model_package(self, ModelPackageArn, CustomerMetadataProperties=None, **_):
        self.updates.append((ModelPackageArn, CustomerMetadataProperties))
        self.packages[ModelPackageArn]["CustomerMetadataProperties"].update(CustomerMetadataProperties or {})


class FakeSNS:
    def __init__(self):
        self.messages = []

    def publish(self, TopicArn, Subject, Message):
        self.messages.append((Subject, Message))


def put_exam(s3, modality, exam_id, truth="AOM", source="confirmed", complete=True, label=True, **extra):
    raw = f"app-uploads/raw/{modality}/{exam_id}/"
    s3.put_object(Bucket=DATA, Key=raw + "metadata.json", Body=json.dumps({"examId": exam_id}).encode())
    s3.put_object(Bucket=DATA, Key=raw + f"{modality}_1.jpg", Body=f"image {exam_id}".encode())
    if complete:
        s3.put_object(Bucket=DATA, Key=raw + "_complete", Body=b"")
    if label:
        body = {"examId": exam_id, "modality": modality, "truthLabel": truth, "truthSource": source,
                "reviewerId": "r1", "labeledAtMs": 1, "modelVersion": "baseline-1",
                "current": {"label": "AOM", "scores": {}}, "shadowModelVersion": None, "shadow": None, **extra}
        s3.put_object(Bucket=DATA, Key=f"app-uploads/labeled/{modality}/{exam_id}/label.json",
                      Body=json.dumps(body).encode())


def tar_bytes(files: dict, mode: str) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out.getvalue()


class FakeLambda:
    """Records invoke() calls; replies with the queued JSON body (optionally as a Lambda FunctionError)."""

    def __init__(self, body=None, function_error=None):
        self.body = {"ok": True, "trials": []} if body is None else body
        self.function_error = function_error
        self.calls = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.calls.append({"FunctionName": FunctionName, "InvocationType": InvocationType,
                           "Payload": json.loads(Payload)})
        reply = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(self.body).encode())}
        if self.function_error:
            reply["FunctionError"] = self.function_error
        return reply
