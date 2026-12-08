"""Fake AWS credentials so boto3 never touches a real account in tests."""
import os

os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ.pop("AWS_PROFILE", None)


def put_rows(table, modality, statuses, counts=None):
    """Write one trial row per pair with the given status (plus optional numeric counts on each)."""
    for pair, row_status in statuses.items():
        table.put_item(Item={"modality": modality, "pair": pair, "status": row_status, **(counts or {})})


def status(table, modality, pair):
    """Return a trial row's status, or None when the row does not exist."""
    item = table.get_item(Key={"modality": modality, "pair": pair}).get("Item")
    return item["status"] if item else None
