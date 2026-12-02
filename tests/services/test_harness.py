import boto3
from moto import mock_aws


@mock_aws
def test_moto_s3_roundtrip():
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="harness")
    s3.put_object(Bucket="harness", Key="k", Body=b"hello")

    assert s3.get_object(Bucket="harness", Key="k")["Body"].read() == b"hello"
