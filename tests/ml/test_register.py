"""Register step and champion selection. No numpy or torch: S3 is moto, SageMaker a small fake."""
import io
import re
import tarfile

import boto3
import pytest

moto = pytest.importorskip("moto")

from evaluation import champion  # noqa: E402
from pipeline import register as reg  # noqa: E402

BUCKET = "artifacts"
MODEL_KEY = "models/lung/runs/exec1/lung-train-1/output/model.tar.gz"
MODEL_URI = f"s3://{BUCKET}/{MODEL_KEY}"
META = re.compile(r"^[\w\s.:/=+\-@]{1,256}$")


class FakeSM:
    def __init__(self, packages=()):
        self.packages = {p["ModelPackageArn"]: p for p in packages}
        self.created = []

    def create_model_package(self, **kwargs):
        self.created.append(kwargs)
        return {"ModelPackageArn": "arn:aws:sagemaker:us-east-2:1:model-package/g/9"}

    def describe_model_package(self, ModelPackageName):
        return self.packages[ModelPackageName]

    def get_paginator(self, _name):
        packages = self.packages

        class Pager:
            def paginate(self, ModelApprovalStatus, **_):
                found = [p for p in reversed(list(packages.values())) if p["ModelApprovalStatus"] == ModelApprovalStatus]
                return [{"ModelPackageSummaryList": [{"ModelPackageArn": p["ModelPackageArn"]} for p in found]}]
        return Pager()


def tar(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def evaluation(passed=True, quick=False):
    return {
        "modality": "lung", "quick": quick, "primary_metric": "icbhi_score",
        "candidate": {"metrics": {"icbhi_score": 0.61, "macro_f1": 0.4, "n": 151}},
        "champion": {"arn": "arn:aws:sagemaker:us-east-2:1:model-package/g/1"},
        "bootstrap": {"icbhi_score": {"diff_ci95": [0.012, 0.09]}},
        "needs_code_changes": False,
        "data_sources": {"icbhi_2017": "40255c326506d19dc3b9800d86d8b1f1f3c3f061e120ed43ea08de8f9bcc881d"},
        "gate": {"passed": passed, "reasons": [] if passed else ["icbhi_score: lower end must be > 0.0"]},
    }


@pytest.fixture
def s3():
    with moto.mock_aws():
        client = boto3.client("s3", region_name="us-east-2")
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-east-2"})
        client.put_object(Bucket=BUCKET, Key=MODEL_KEY, Body=tar({
            "lung_sound_cnn.onnx": b"onnx", "lung_sound_cnn_spec.json": b"{}",
            "lung_sound_cnn_weights.pth": b"w", "train_history.json": b"{}", "sub/evil.onnx": b"x"}))
        yield client


def call(sm, s3, ev):
    return reg.register(sm, s3, ev, modality="lung", group="g", model_uri=MODEL_URI,
                        evaluation_uri="s3://artifacts/models/lung/runs/exec1/evaluation/evaluation.json",
                        image_uri="img", execution_arn="arn:aws:sagemaker:us-east-2:1:pipeline/p/execution/abc",
                        git_sha="abc123", training_image="train-img")


def test_quick_run_never_registers(s3):
    sm = FakeSM()
    assert call(sm, s3, evaluation(quick=True))["registered"] is False
    assert sm.created == []


def test_failed_gate_succeeds_without_registering(s3):
    sm = FakeSM()
    result = call(sm, s3, evaluation(passed=False))
    assert result["registered"] is False
    assert result["reason"].startswith("gate failed: ") and "lower end" in result["reason"]
    assert sm.created == []
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET, Prefix="models/lung/runs/exec1/lung-train-1/app/")


def test_passed_gate_registers_pending_with_app_files(s3):
    sm = FakeSM()
    result = call(sm, s3, evaluation())
    assert result["registered"] and result["artifacts_uri"] == f"s3://{BUCKET}/models/lung/runs/exec1/lung-train-1/app/"
    keys = sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="models/lung/runs/exec1/lung-train-1/app/")["Contents"])
    assert [k.rsplit("/", 1)[1] for k in keys] == ["lung_sound_cnn.onnx", "lung_sound_cnn_spec.json"]

    created = sm.created[0]
    assert created["ModelApprovalStatus"] == "PendingManualApproval"
    assert created["InferenceSpecification"]["Containers"][0]["ModelDataUrl"] == MODEL_URI
    props = created["CustomerMetadataProperties"]
    assert props["source"] == "pipeline" and props["modality"] == "lung" and "stage" not in props
    assert props["artifacts_uri"] == result["artifacts_uri"]
    assert props["metrics"] == "icbhi_score=0.6100 macro_f1=0.4000 n=151 diff_ci95=0.0120..0.0900"
    assert props["training_image"] == "train-img"
    assert all(META.match(v) for v in props.values()), props


def test_meta_value_sanitizes():
    assert reg.meta_value('{"a": 1, "b": [2]}') == "--a-: 1- -b-: -2--"
    assert reg.meta_value("") == "none"
    assert len(reg.meta_value("x" * 400)) == 256


def package(version, status, stage=None):
    meta = {"stage": stage} if stage else {}
    return {"ModelPackageArn": f"arn:g/{version}", "ModelPackageVersion": version, "ModelApprovalStatus": status,
            "CustomerMetadataProperties": meta,
            "InferenceSpecification": {"Containers": [{"ModelDataUrl": f"s3://b/{version}.tar.gz"}]}}


def test_champion_prefers_stage_current_over_newer_approved():
    sm = FakeSM([package(1, "Approved", "current"), package(2, "Approved"), package(3, "PendingManualApproval")])
    assert champion.find(sm, "g")["ModelPackageVersion"] == 1


def test_champion_falls_back_to_newest_non_retired_approved():
    sm = FakeSM([package(1, "Approved"), package(2, "Approved"), package(3, "Approved", "retired")])
    assert champion.find(sm, "g")["ModelPackageVersion"] == 2
    assert champion.find(FakeSM([package(1, "PendingManualApproval")]), "g") is None
