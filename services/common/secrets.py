"""Reads a secret string once per Lambda container."""
import boto3
from botocore.exceptions import ClientError

_cache: dict[str, str] = {}
_NO_VALUE = "secret has no value: set it before enabling dispatch"


def get_secret_string(secret_arn: str, client=None) -> str:
    """Secret's string value; RuntimeError if it was never set or is blank."""
    if secret_arn in _cache:
        return _cache[secret_arn]
    sm = client or boto3.client("secretsmanager")
    try:
        value = sm.get_secret_value(SecretId=secret_arn).get("SecretString")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
        value = None
    if not value or not value.strip():
        raise RuntimeError(_NO_VALUE)
    _cache[secret_arn] = value
    return value


def clear_cache() -> None:
    _cache.clear()
