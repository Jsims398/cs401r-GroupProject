"""End-to-end check of the ingest + label API on LocalStack ONLY (never real AWS).

Usage: python tests/e2e/ingest_label_e2e.py <rest_api_id> <data_bucket> <alert_topic_arn>
The promote alert is read from an SQS queue ("e2e-alerts") subscribed to the SNS topic.
The API key is read from the API_KEY environment variable and never printed.
"""
import io
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid

import boto3

LOCALSTACK = "http://localhost:4566"


def wav_silence(seconds: float = 0.5, rate: int = 16_000) -> bytes:
    samples = int(seconds * rate)
    data = b"\x00\x00" * samples
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(data))
    return header + data


def post_json(url: str, body: dict, api_key: str | None):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["x-api-key"] = api_key
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def post_multipart(url: str, fields: dict, filename: str, content: bytes) -> int:
    boundary = uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
              f"Content-Type: audio/wav\r\n\r\n".encode())
    buf.write(content + f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, data=buf.getvalue(), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def localstack_client(service: str, region: str):
    return boto3.client(service, endpoint_url=LOCALSTACK, region_name=region,
                        aws_access_key_id="test", aws_secret_access_key="test")


def ensure_alert_queue(sns, sqs, topic_arn: str, name: str = "e2e-alerts") -> str:
    """Creates the test queue, subscribes it to the topic (raw delivery off) and empties it."""
    queue_url = sqs.create_queue(QueueName=name)["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn,
                  Attributes={"RawMessageDelivery": "false"})
    sqs.purge_queue(QueueUrl=queue_url)
    time.sleep(1)
    return queue_url


def drain_alerts(sqs, queue_url: str, wait_s: float = 8.0) -> list[dict]:
    """Reads every alert that arrives within wait_s; returns [{"subject", "message"}]."""
    found, deadline = [], time.time() + wait_s
    while time.time() < deadline:
        resp = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=1)
        for m in resp.get("Messages", []):
            envelope = json.loads(m["Body"])
            found.append({"subject": envelope.get("Subject", ""), "message": envelope.get("Message", "")})
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"])
    return found


def check(ok: bool, message: str) -> None:
    print(("PASS: " if ok else "FAIL: ") + message)
    if not ok:
        sys.exit(1)


def main():
    api_id, bucket, topic_arn = sys.argv[1:4]
    region = topic_arn.split(":")[3]
    api_key = os.environ["API_KEY"]
    base = f"{LOCALSTACK}/restapis/{api_id}/v1/_user_request_/"
    s3 = localstack_client("s3", region)
    sqs = localstack_client("sqs", region)
    queue_url = ensure_alert_queue(localstack_client("sns", region), sqs, topic_arn)

    print("== 1. upload a synthetic lung exam ==")
    exam = str(uuid.uuid4())
    audio = wav_silence()
    status, body = post_json(base + "uploads", {
        "examId": exam,
        "metadata": {"modality": "lung", "label": "normal", "sex": "unknown", "ageRange": "unknown"},
        "files": [{"name": "lung_e2e.wav", "contentType": "audio/wav", "sizeBytes": len(audio)}],
    }, api_key)
    check(status == 200 and len(body.get("uploads", [])) == 1, f"POST uploads -> {status}")
    target = body["uploads"][0]
    check(post_multipart(target["url"], target["fields"], "lung_e2e.wav", audio) in (200, 204),
          "file POSTed to presigned target")
    status, body = post_json(base + f"uploads/{exam}/complete", {}, api_key)
    check((status, body.get("status")) == (200, "complete"), f"POST complete -> {status}")
    keys = {o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=f"app-uploads/raw/lung/{exam}/").get("Contents", [])}
    expected = {f"app-uploads/raw/lung/{exam}/{n}" for n in ("lung_e2e.wav", "metadata.json", "_complete")}
    check(expected <= keys, "raw/lung/<exam>/ has the WAV, metadata.json and _complete")

    print("== 2. six labels where only the shadow is right ==")
    # A fresh shadow version per run: a decided trial stays decided, so reruns need a new pair.
    shadow_version = f"e2e-{uuid.uuid4().hex[:8]}"
    print(f"version pair: baseline-1#{shadow_version}")
    label = {"modality": "lung", "truthLabel": "crackle", "truthSource": "review", "reviewerId": "e2e",
             "labeledAtMs": 1796047509000, "modelVersion": "baseline-1",
             "current": {"label": "normal"}, "shadowModelVersion": shadow_version, "shadow": {"label": "crackle"}}
    decisions = []
    for _ in range(6):
        status, body = post_json(base + f"exams/{uuid.uuid4()}/label", label, api_key)
        check(status == 200, f"POST label -> {status} {body}")
        decisions.append(body["decision"])
    check(decisions == ["open"] * 5 + ["promote"], f"decisions {decisions}")
    alerts = drain_alerts(sqs, queue_url)
    check(len(alerts) == 1, f"exactly one SNS alert on the queue (got {len(alerts)})")
    expect_subject = f"[AI for Life] lung shadow {shadow_version}: ready to promote"
    check(alerts[0]["subject"] == expect_subject, f"alert subject is '{expect_subject}'")
    for needle in ("n: 6", "only shadow right: 6", "p = 0.0312"):
        check(needle in alerts[0]["message"], f"alert body contains '{needle}'")

    print("== 3. a seventh label is stored but not counted ==")
    status, body = post_json(base + f"exams/{uuid.uuid4()}/label", label, api_key)
    check(status == 200 and body["counted"] is False, f"7th label counted={body.get('counted')}")
    check(drain_alerts(sqs, queue_url, 3.0) == [], "no second alert")

    print("== 4. request without API key ==")
    status, _ = post_json(base + f"exams/{uuid.uuid4()}/label", label, None)
    if status == 403:
        print("PASS: missing x-api-key -> 403")
    else:
        print(f"NOTE: missing x-api-key -> {status}; LocalStack Community does not enforce API keys "
              "(real API Gateway does: api_key_required = true)")


if __name__ == "__main__":
    main()
