"""End-to-end check of the OTA shadow release on LocalStack ONLY (never real AWS).

Driven by scripts/e2e-shadow-ota.sh, which sets the E2E_* variables, API_KEY and the PATH
shims that scripts/publish-model.sh needs. The API key and presigned URLs are never printed.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid

import boto3

from ingest_label_e2e import (check, drain_alerts, ensure_alert_queue, localstack_client,
                              post_json)

CURRENT_V, SHADOW_V, RETIRE_V = "2026-12-07", "2026-12-08", "2026-12-09"
PAIR = f"{CURRENT_V}#{SHADOW_V}"


def run_publish(*args: str) -> str:
    done = subprocess.run([os.environ.get("E2E_BASH", "bash"), "scripts/publish-model.sh", *args], capture_output=True, text=True)
    check(done.returncode == 0, f"publish-model.sh {' '.join(args[:3])} (exit {done.returncode})"
          + ("" if done.returncode == 0 else "\n" + done.stdout[-800:] + done.stderr[-800:]))
    return done.stdout


def manifest(base: str, body: dict, api_key: str):
    return post_json(base + "models/skin/latest", body, api_key)


def download_matches(manifest_body: dict) -> bool:
    """Downloads the presigned URL with no API key and TLS verification on."""
    with urllib.request.urlopen(manifest_body["url"], timeout=120) as r:
        data = r.read()
    return len(data) == manifest_body["sizeBytes"] and hashlib.sha256(data).hexdigest() == manifest_body["sha256"]


def clean_skin(s3, bucket: str, trials) -> None:
    """Re-runnability (LocalStack only): empty models/skin/ and every trial row.

    All trial rows go, not just skin: decided rows left by make e2e-ingest-label count as
    "running" in the digest, which would break the exact "1 running" assertion.
    """
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="models/skin/"):
        for obj in page.get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=obj["Key"])
    for row in trials.scan(ProjectionExpression="modality, pair")["Items"]:
        trials.delete_item(Key={"modality": row["modality"], "pair": row["pair"]})


def post_labels(base: str, api_key: str, current_v: str, shadow_v: str, count: int) -> list:
    """Labels where the shadow is right and the current model wrong; returns each decision."""
    label = {"modality": "skin", "truthLabel": "MEL", "truthSource": "review", "reviewerId": "e2e",
             "labeledAtMs": 1796047509000, "modelVersion": current_v,
             "current": {"label": "NV"}, "shadowModelVersion": shadow_v, "shadow": {"label": "MEL"}}
    decisions = []
    for _ in range(count):
        status, body = post_json(base + f"exams/{uuid.uuid4()}/label", label, api_key)
        check(status == 200, f"POST label -> {status}")
        decisions.append(body["decision"])
    return decisions


def trial_status(trials, pair: str):
    return trials.get_item(Key={"modality": "skin", "pair": pair}, ConsistentRead=True).get("Item", {}).get("status")


def variant(src: str, newlines: int) -> str:
    """Copy of the model folder with `newlines` extra newlines at the end of the spec JSON.

    Same model, different bundle bytes: model-admin refuses a shadow identical to current.
    """
    dst = tempfile.mkdtemp(prefix="e2e-skin-")
    shutil.copytree(src, dst, dirs_exist_ok=True)
    spec = next(f for f in os.listdir(dst) if f.endswith("_spec.json"))
    with open(os.path.join(dst, spec), "a", encoding="utf-8") as f:
        f.write(chr(10) * newlines)
    return dst


def main():
    api_key = os.environ["API_KEY"]
    api_id, bucket = os.environ["E2E_API_ID"], os.environ["E2E_ARTIFACTS_BUCKET"]
    topic_arn, src = os.environ["E2E_TOPIC_ARN"], os.environ["E2E_SKIN_SRC"]
    region = topic_arn.split(":")[3]
    base = f"https://{api_id}.execute-api.localhost.localstack.cloud:4566/v1/"
    s3, sqs = localstack_client("s3", region), localstack_client("sqs", region)
    trials = boto3.resource("dynamodb", endpoint_url="http://localhost:4566", region_name=region,
                                          aws_access_key_id="test", aws_secret_access_key="test").Table(os.environ["E2E_TRIALS_TABLE"])
    lam = localstack_client("lambda", region)

    print("== 0. reset skin state and subscribe the test queue ==")
    clean_skin(s3, bucket, trials)
    queue_url = ensure_alert_queue(localstack_client("sns", region), sqs, topic_arn)
    check(True, "models/skin/ and all trial rows cleared; queue e2e-alerts subscribed")

    print("== 1. publish skin current and shadow ==")
    run_publish("skin", src, CURRENT_V)
    run_publish("--slot", "shadow", "skin", variant(src, 1), SHADOW_V)
    check(trial_status(trials, PAIR) is None, "no trial row yet (rows are created by the first label)")

    print("== 2. manifests over HTTPS API Gateway ==")
    bodies = {}
    for slot, req, version in (("current", {}, CURRENT_V), ("shadow", {"slot": "shadow"}, SHADOW_V)):
        status, body = manifest(base, req, api_key)
        check(status == 200 and body.get("slot") == slot and body.get("version") == version,
              f"{slot} manifest -> {status}, slot={body.get('slot')} version={body.get('version')}")
        check(str(body.get("url", "")).startswith("https://"), f"{slot} url is https")
        check(download_matches(body), f"{slot} bundle downloads without API key; size and sha256 match")
        bodies[slot] = body

    print("== 3. six labels where only the shadow is right ==")
    drain_alerts(sqs, queue_url, 1.0)
    decisions = post_labels(base, api_key, CURRENT_V, SHADOW_V, 6)
    check(decisions == ["open"] * 5 + ["promote"], f"decisions {decisions}")
    alerts = drain_alerts(sqs, queue_url)
    check(len(alerts) == 1, f"exactly one SNS alert (got {len(alerts)})")
    check(alerts[0]["subject"] == f"[AI for Life] skin shadow {SHADOW_V}: ready to promote",
          f"alert subject: {alerts[0]['subject']}")

    print("== 4. daily digest ==")
    resp = lam.invoke(FunctionName=os.environ["E2E_DIGEST_FUNCTION"], Payload=b"{}")
    check("FunctionError" not in resp, "trial-digest invoked without error")
    alerts = drain_alerts(sqs, queue_url)
    subjects = [a["subject"] for a in alerts]
    check(subjects == ["[AI for Life] shadow trials daily: 1 running"], f"digest subjects {subjects}")

    print("== 5. promote ==")
    run_publish("--promote", "skin", SHADOW_V)
    status, now = manifest(base, {}, api_key)
    check(status == 200 and now["version"] == SHADOW_V, f"current is now {now.get('version')}")
    check(now["publishedAt"] > bodies["current"]["publishedAt"], "publishedAt is larger than the old current")
    check(now["sha256"] == bodies["shadow"]["sha256"], "sha256 equals the shadow's")
    status, _ = manifest(base, {"slot": "shadow"}, api_key)
    check(status == 404, f"shadow slot -> {status}")
    check(trial_status(trials, PAIR) == "promoted", f"trial row {PAIR} is {trial_status(trials, PAIR)}")

    print("== 6. publish another shadow and retire it ==")
    run_publish("--slot", "shadow", "skin", variant(src, 2), RETIRE_V)
    status, body = manifest(base, {"slot": "shadow"}, api_key)
    check(status == 200 and body["version"] == RETIRE_V, f"shadow {RETIRE_V} is served")
    check(post_labels(base, api_key, SHADOW_V, RETIRE_V, 1) == ["open"], "one label opens the trial row (still open)")
    run_publish("--retire", "skin", RETIRE_V)
    status, _ = manifest(base, {"slot": "shadow"}, api_key)
    check(status == 404, f"shadow slot after retire -> {status}")
    retire_pair = f"{SHADOW_V}#{RETIRE_V}"
    check(trial_status(trials, retire_pair) == "retired", f"trial row {retire_pair} is {trial_status(trials, retire_pair)}")
    print("ALL PASS")


if __name__ == "__main__":
    sys.exit(main())
