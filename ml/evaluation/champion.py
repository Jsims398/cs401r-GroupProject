"""Find and fetch the champion: the package with stage=current, else the newest Approved (§6.4)."""
import tarfile
from pathlib import Path

from mlcommon import parse_s3_uri

APPROVED = "Approved"


def find(sm, group: str):
    """Returns the champion's DescribeModelPackage dict, or None if the group has no approved model."""
    arns = []
    for page in sm.get_paginator("list_model_packages").paginate(
            ModelPackageGroupName=group, ModelApprovalStatus=APPROVED, SortBy="CreationTime", SortOrder="Descending"):
        arns += [p["ModelPackageArn"] for p in page.get("ModelPackageSummaryList", [])]
    described = [sm.describe_model_package(ModelPackageName=a) for a in arns]
    current = [p for p in described if (p.get("CustomerMetadataProperties") or {}).get("stage") == "current"]
    if current:
        return current[0]
    live = [p for p in described if (p.get("CustomerMetadataProperties") or {}).get("stage") != "retired"]
    return live[0] if live else None


def fetch(s3, package: dict, dest: Path) -> Path:
    """Download and unpack the champion's model.tar.gz (top-level regular files only)."""
    url = package["InferenceSpecification"]["Containers"][0]["ModelDataUrl"]
    bucket, key = parse_s3_uri(url)
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / "model.tar.gz"
    s3.download_file(bucket, key, str(archive))
    with tarfile.open(archive, "r:*") as tar:
        for member in tar.getmembers():
            name = member.name.removeprefix("./")
            if member.isreg() and "/" not in name and ".." not in name:
                (dest / name).write_bytes(tar.extractfile(member).read())
    archive.unlink()
    return dest


def summary(package: dict | None) -> dict | None:
    if package is None:
        return None
    meta = package.get("CustomerMetadataProperties") or {}
    return {
        "arn": package["ModelPackageArn"],
        "version": package.get("ModelPackageVersion"),
        "release_version": meta.get("release_version"),
        "stage": meta.get("stage"),
        "source": meta.get("source"),
        "model_data_url": package["InferenceSpecification"]["Containers"][0]["ModelDataUrl"],
    }
