"""AWS Lambda handler triggered by DynamoDB Streams for REJECTED_FRAUD events.

Publishes internal alerts to Amazon SNS (SOC/Operations) and archives immutable
evidence in Amazon S3. Unhandled errors propagate so Lambda routes failed events
to the configured SQS Dead Letter Queue (DLQ).
"""

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

BOTO_CONFIG = Config(
    retries={"total_max_attempts": 3, "mode": "adaptive"},
    connect_timeout=2,
    read_timeout=3,
)

_sns_client = None
_s3_client = None


def _get_sns():
    global _sns_client
    if _sns_client is None:
        _sns_client = boto3.client("sns", config=BOTO_CONFIG)
    return _sns_client


def _get_s3():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3", config=BOTO_CONFIG)
    return _s3_client


def _extract_attr(image: dict[str, Any], key: str, default: Any = None) -> Any:
    raw = image.get(key)
    if not isinstance(raw, dict):
        return default
    if "S" in raw:
        return raw["S"]
    if "N" in raw:
        return int(raw["N"])
    if "BOOL" in raw:
        return bool(raw["BOOL"])
    return default


def handler(event: dict[str, Any], _context: Any) -> dict[str, int]:
    topic_arn = os.environ["FRAUD_SNS_TOPIC_ARN"]
    audit_bucket = os.environ["AUDIT_S3_BUCKET"]
    sns = _get_sns()
    s3 = _get_s3()

    processed = 0
    for record in event.get("Records", []):
        if record.get("eventName") != "INSERT":
            continue
        new_image = record.get("dynamodb", {}).get("NewImage", {})
        if _extract_attr(new_image, "status") != "REJECTED_FRAUD":
            continue

        tx_id = _extract_attr(new_image, "transaction_id", "UNKNOWN")
        wallet_id = _extract_attr(new_image, "wallet_id", "UNKNOWN")
        payload = {
            "event_type": "FRAUD_REJECTED",
            "transaction_id": tx_id,
            "wallet_id": wallet_id,
            "actor_user_id": _extract_attr(new_image, "actor_user_id"),
            "operation_type": _extract_attr(new_image, "type"),
            "amount_cop": _extract_attr(new_image, "amount_cop", 0),
            "reason_code": _extract_attr(new_image, "reason_code"),
            "flagged": _extract_attr(new_image, "flagged", False),
            "correlation_id": _extract_attr(new_image, "correlation_id", "-"),
            "created_at": _extract_attr(new_image, "created_at"),
            "processed_at": datetime.now(UTC).isoformat(),
        }

        sns.publish(
            TopicArn=topic_arn,
            Subject=f"[Nequi Fraud Alert] {payload['reason_code']} - {wallet_id}",
            Message=json.dumps(payload),
        )

        date_prefix = datetime.now(UTC).strftime("%Y/%m/%d")
        s3_key = f"fraud-events/{date_prefix}/{wallet_id}/{tx_id}.json"
        s3.put_object(
            Bucket=audit_bucket,
            Key=s3_key,
            Body=json.dumps(payload).encode("utf-8"),
            ContentType="application/json",
        )

        logger.info(json.dumps({"message": "fraud_alert_processed", **payload}))
        processed += 1

    return {"processed": processed}
