"""POST /uploads and POST /uploads/{examId}/complete (contract: app docs/api/ingest-api.md)."""
import json

from botocore.exceptions import ClientError

from ingest.errors import NotFound
from ingest.validation import MAX_FILE_BYTES, UploadRequest
from shadow_trials.labels import MODALITIES

PRESIGN_EXPIRY_S = 300


def exam_prefix(modality: str, exam_id: str) -> str:
    return f"app-uploads/raw/{modality}/{exam_id}/"


def create_upload(req: UploadRequest, s3, bucket: str) -> dict:
    """Writes metadata.json and returns one presigned POST per requested file."""
    prefix = exam_prefix(req.modality, req.exam_id)
    s3.put_object(
        Bucket=bucket,
        Key=prefix + "metadata.json",
        Body=json.dumps({**req.metadata, "examId": req.exam_id}).encode(),
        ContentType="application/json",
    )
    uploads = []
    for f in req.files:
        post = s3.generate_presigned_post(
            Bucket=bucket,
            Key=prefix + f.name,
            Conditions=[["content-length-range", 1, MAX_FILE_BYTES]],
            ExpiresIn=PRESIGN_EXPIRY_S,
        )
        uploads.append({"name": f.name, "url": post["url"], "fields": post["fields"]})
    return {"examId": req.exam_id, "uploads": uploads}


def complete_upload(exam_id: str, s3, bucket: str) -> dict:
    """Marks an exam complete; 404 when no upload was ever created for it."""
    for modality in MODALITIES:
        prefix = exam_prefix(modality, exam_id)
        try:
            s3.head_object(Bucket=bucket, Key=prefix + "metadata.json")
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                continue
            raise
        s3.put_object(Bucket=bucket, Key=prefix + "_complete", Body=b"")
        return {"examId": exam_id, "status": "complete"}
    raise NotFound("no upload exists for this examId")
