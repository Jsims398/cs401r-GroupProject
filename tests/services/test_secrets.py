import boto3
import pytest
from moto import mock_aws

from services.common import secrets


@pytest.fixture(autouse=True)
def clear_cache():
    secrets.clear_cache()
    yield
    secrets.clear_cache()


@mock_aws
def test_returns_value():
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="tok", SecretString="test-token")["ARN"]

    assert secrets.get_secret_string(arn, client=sm) == "test-token"


@mock_aws
def test_cached_second_call():
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="tok", SecretString="test-token")["ARN"]
    calls = []

    class Counting:
        def get_secret_value(self, **kw):
            calls.append(kw)
            return sm.get_secret_value(**kw)

    secrets.get_secret_string(arn, client=Counting())
    secrets.get_secret_string(arn, client=Counting())

    assert len(calls) == 1


@mock_aws
def test_secret_without_value_raises():
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="tok")["ARN"]

    with pytest.raises(RuntimeError, match="secret has no value"):
        secrets.get_secret_string(arn, client=sm)


@mock_aws
def test_blank_secret_raises():
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="tok", SecretString="   ")["ARN"]

    with pytest.raises(RuntimeError, match="secret has no value"):
        secrets.get_secret_string(arn, client=sm)
