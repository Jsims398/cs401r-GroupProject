"""API Gateway (REST, proxy integration) entry point for the ingest API."""
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Callable

import boto3
from botocore.config import Config

from common.notify import publish_alert
from ingest.errors import BadRequest, LabelConflict, NotFound, TooLarge, TransientConflict
from ingest.labels import LabelSettings, post_label
from ingest.uploads import complete_upload, create_upload
from ingest.validation import validate_exam_id, validate_upload_request

log = logging.getLogger()
log.setLevel(logging.INFO)


@dataclass
class Deps:
    s3: Any
    bucket: str
    ddb: Any = None
    settings: Any = None
    notify: Callable[[str, str, str], None] | None = None


def default_deps() -> Deps:
    region = os.environ.get("AWS_REGION", "us-east-1")
    endpoint = os.environ.get("S3_ENDPOINT_URL") or f"https://s3.{region}.amazonaws.com"
    s3 = boto3.client(
        "s3",
        region_name=region,
        endpoint_url=endpoint,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    sns = boto3.client("sns", region_name=region)
    return Deps(
        s3=s3,
        bucket=os.environ["DATA_BUCKET"],
        ddb=boto3.resource("dynamodb", region_name=region),
        settings=LabelSettings.from_env(),
        notify=lambda topic, subject, message: publish_alert(sns, topic, subject, message),
    )


_deps: Deps | None = None


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    global _deps
    if deps is None:
        _deps = _deps or default_deps()
        deps = _deps
    route = event.get("resource")
    exam_id = (event.get("pathParameters") or {}).get("examId")
    try:
        body = _json_body(event)
        result = _dispatch(route, exam_id, body, deps)
        return _response(200, result)
    except TooLarge as e:
        return _response(413, {"error": str(e)})
    except BadRequest as e:
        return _response(400, {"error": str(e)})
    except NotFound as e:
        return _response(404, {"error": str(e)})
    except LabelConflict as e:
        return _response(409, {"error": str(e)})
    except TransientConflict as e:
        return _response(503, {"error": str(e)})
    except Exception:
        log.exception("unhandled error route=%s examId=%s", route, exam_id)
        return _response(500, {"error": "internal error"})


def _dispatch(route: str, exam_id: str | None, body: dict, deps: Deps) -> dict:
    if route == "/uploads":
        return create_upload(validate_upload_request(body), deps.s3, deps.bucket)
    if route == "/uploads/{examId}/complete":
        return complete_upload(validate_exam_id(exam_id), deps.s3, deps.bucket)
    if route == "/exams/{examId}/label":
        return post_label(exam_id, body, deps)
    raise NotFound("unknown route")


def _json_body(event: dict) -> dict:
    raw = event.get("body") or "{}"
    try:
        body = json.loads(raw)
    except ValueError:
        raise BadRequest("body must be valid JSON") from None
    if not isinstance(body, dict):
        raise BadRequest("body must be a JSON object")
    return body


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
