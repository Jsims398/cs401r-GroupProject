"""Local stand-in for the deployed API, to test scripts/verify-api.sh without AWS or Docker.

Runs the real Lambda handlers (services/ingest, services/model_dist) behind a tiny HTTP server
that behaves like the API Gateway REST stage: POST only, x-api-key required (403 otherwise),
proxy events with `resource` and `pathParameters`. S3 and DynamoDB are a moto server on
localhost, so presigned URLs are real and curl can download the bundle.

    python tests/e2e/api_stub.py [port]        # prints BASE, KEY, BUCKET then serves

Seeded state: a current model for every modality, a shadow only for skin (the other shadow
slots are empty, so the 404 path is exercised).
"""
import hashlib
import io
import json
import os
import re
import sys
import tarfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.update(AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_DEFAULT_REGION="us-east-2")
os.environ.pop("AWS_PROFILE", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))

import boto3  # noqa: E402
from botocore.config import Config  # noqa: E402
from moto.server import ThreadedMotoServer  # noqa: E402

from ingest import handler as ingest  # noqa: E402
from ingest.labels import LabelSettings  # noqa: E402
from model_dist import handler as model_dist  # noqa: E402
from shadow_trials.scoring import Rule  # noqa: E402

KEY = "stub-api-key-0123456789"
DATA, ARTIFACTS = "stub-data", "stub-artifacts"
OUTCOMES, TRIALS = "outcomes", "trials"
MOTO_PORT = 5765

ROUTES = [  # (regex on the path after the stage, API Gateway resource, path parameter name)
    (re.compile(r"^uploads$"), "/uploads", None),
    (re.compile(r"^uploads/([^/]+)/complete$"), "/uploads/{examId}/complete", "examId"),
    (re.compile(r"^exams/([^/]+)/label$"), "/exams/{examId}/label", "examId"),
    (re.compile(r"^models/([^/]+)/latest$"), "/models/{modality}/latest", "modality"),
]


def clients():
    endpoint = f"http://127.0.0.1:{MOTO_PORT}"
    cfg = Config(signature_version="s3v4", s3={"addressing_style": "path"})
    s3 = boto3.client("s3", region_name="us-east-2", endpoint_url=endpoint, config=cfg)
    ddb = boto3.resource("dynamodb", region_name="us-east-2", endpoint_url=endpoint)
    return s3, ddb


def bundle(modality: str, version: str) -> tuple[bytes, list[str]]:
    files = {f"{modality}.onnx": b"onnx-" + version.encode(), "spec.json": b'{"specVersion":"1"}'}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue(), sorted(files)


def seed(s3, ddb):
    for b in (DATA, ARTIFACTS):
        s3.create_bucket(Bucket=b, CreateBucketConfiguration={"LocationConstraint": "us-east-2"})
    for modality in ("heart", "lung", "ear", "skin"):
        slots = [("current", "baseline-1")] + ([("shadow", "stub-2")] if modality == "skin" else [])
        for slot, version in slots:
            data, files = bundle(modality, version)
            name = f"{modality}-{version}.tar.bz2"
            s3.put_object(Bucket=ARTIFACTS, Key=f"models/{modality}/{version}/{name}", Body=data)
            pointer = {"version": version, "publishedAt": 1796047509000, "specVersion": "1",
                       "sha256": hashlib.sha256(data).hexdigest(), "sizeBytes": len(data),
                       "bundle": name, "files": files}
            s3.put_object(Bucket=ARTIFACTS, Key=f"models/{modality}/{slot}.json", Body=json.dumps(pointer))
    ddb.create_table(
        TableName=OUTCOMES, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "examId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "examId", "AttributeType": "S"},
                              {"AttributeName": "trial", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{"IndexName": "trial-index",
                                 "KeySchema": [{"AttributeName": "trial", "KeyType": "HASH"}],
                                 "Projection": {"ProjectionType": "ALL"}}],
    )
    ddb.create_table(
        TableName=TRIALS, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "modality", "KeyType": "HASH"}, {"AttributeName": "pair", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "modality", "AttributeType": "S"},
                              {"AttributeName": "pair", "AttributeType": "S"}],
    )


def make_handler(ingest_deps, dist_deps, sent):
    class Api(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status: int, body: dict):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # API Gateway answers undefined methods like a missing key
            self._send(403, {"message": "Missing Authentication Token"})

        def do_POST(self):
            path = self.path.split("?", 1)[0].lstrip("/")
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
            for pattern, resource, param in ROUTES:
                m = pattern.match(path)
                if m:
                    break
            else:
                return self._send(403, {"message": "Missing Authentication Token"})
            if self.headers.get("x-api-key") != KEY:
                return self._send(403, {"message": "Forbidden"})
            event = {"resource": resource, "httpMethod": "POST", "body": body,
                     "pathParameters": {param: m.group(1)} if param else None}
            if resource.startswith("/models/"):
                out = model_dist.handler(event, None, dist_deps)
            else:
                out = ingest.handler(event, None, ingest_deps)
            self._send(out["statusCode"], json.loads(out["body"]))

    return Api


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    moto = ThreadedMotoServer(ip_address="127.0.0.1", port=MOTO_PORT)
    moto.start()
    s3, ddb = clients()
    seed(s3, ddb)
    sent = []
    settings = LabelSettings(outcomes_table=OUTCOMES, trials_table=TRIALS, rule=Rule(50, 200, 0.05),
                             alert_topic_arn="arn:stub", model_admin_function="stub")
    ingest_deps = ingest.Deps(s3=s3, bucket=DATA, ddb=ddb, settings=settings,
                              notify=lambda *a: sent.append(a))
    dist_deps = model_dist.Deps(s3=s3, bucket=ARTIFACTS)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(ingest_deps, dist_deps, sent))
    print(f"BASE=http://127.0.0.1:{port}/", flush=True)
    print(f"KEY={KEY}", flush=True)
    print(f"BUCKET={DATA}", flush=True)
    try:
        server.serve_forever()
    finally:
        moto.stop()


if __name__ == "__main__":
    main()
