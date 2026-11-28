import importlib.util
import json
from pathlib import Path

import boto3
from moto import mock_aws

LAMBDA_PATH = Path(__file__).resolve().parents[2] / "lambda" / "fraud_processor.py"


def _load_fraud_module():
    spec = importlib.util.spec_from_file_location("fraud_processor", LAMBDA_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_fraud_lambda_publishes_sns_and_archives_s3(monkeypatch):
    with mock_aws():
        sns = boto3.client("sns", region_name="us-east-2")
        s3 = boto3.client("s3", region_name="us-east-2")

        topic_arn = sns.create_topic(Name="nequi-fraud-alerts")["TopicArn"]
        bucket_name = "nequi-audit-logs-test"
        s3.create_bucket(
            Bucket=bucket_name,
            CreateBucketConfiguration={"LocationConstraint": "us-east-2"},
        )

        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
        monkeypatch.setenv("FRAUD_SNS_TOPIC_ARN", topic_arn)
        monkeypatch.setenv("AUDIT_S3_BUCKET", bucket_name)

        mod = _load_fraud_module()
        mod._sns_client = None
        mod._s3_client = None

        event = {
            "Records": [
                {
                    "eventName": "INSERT",
                    "dynamodb": {
                        "NewImage": {
                            "transaction_id": {"S": "TX-OK-1"},
                            "wallet_id": {"S": "NEQ-1111"},
                            "status": {"S": "COMPLETED"},
                        }
                    },
                },
                {
                    "eventName": "INSERT",
                    "dynamodb": {
                        "NewImage": {
                            "transaction_id": {"S": "TX-FRAUD-99"},
                            "wallet_id": {"S": "NEQ-1111"},
                            "actor_user_id": {"S": "user-alice"},
                            "type": {"S": "TRANSFER_OUT"},
                            "amount_cop": {"N": "2500000"},
                            "status": {"S": "REJECTED_FRAUD"},
                            "reason_code": {"S": "RULE_MAX_TX_AMOUNT"},
                            "flagged": {"BOOL": True},
                            "correlation_id": {"S": "corr-abc123"},
                            "created_at": {"S": "2026-11-27T20:00:00+00:00"},
                        }
                    },
                },
            ]
        }

        result = mod.handler(event, None)
        assert result == {"processed": 1}

        objs = s3.list_objects_v2(Bucket=bucket_name).get("Contents", [])
        assert len(objs) == 1
        archived = json.loads(
            s3.get_object(Bucket=bucket_name, Key=objs[0]["Key"])["Body"].read().decode("utf-8")
        )
        assert archived["transaction_id"] == "TX-FRAUD-99"
        assert archived["reason_code"] == "RULE_MAX_TX_AMOUNT"
        assert archived["correlation_id"] == "corr-abc123"
