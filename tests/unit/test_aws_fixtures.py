import os

import boto3


def test_s3_and_ssm_are_mocked_with_fake_credentials() -> None:
    assert os.environ["AWS_EC2_METADATA_DISABLED"] == "true"

    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="research-fixture")
    assert s3.head_bucket(Bucket="research-fixture")["ResponseMetadata"]["HTTPStatusCode"] == 200

    ssm = boto3.client("ssm")
    ssm.put_parameter(Name="/research/fixture", Type="String", Value="synthetic")
    assert ssm.get_parameter(Name="/research/fixture")["Parameter"]["Value"] == "synthetic"
