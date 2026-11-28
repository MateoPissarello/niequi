from functools import lru_cache

import boto3
from botocore.config import Config

from app.config import get_settings

BOTO_CONFIG = Config(
    retries={"total_max_attempts": 3, "mode": "adaptive"},
    connect_timeout=2,
    read_timeout=3,
    max_pool_connections=50,
)


@lru_cache
def get_dynamodb_client():
    settings = get_settings()
    return boto3.client("dynamodb", region_name=settings.aws_region, config=BOTO_CONFIG)


@lru_cache
def get_dynamodb_resource():
    settings = get_settings()
    return boto3.resource("dynamodb", region_name=settings.aws_region, config=BOTO_CONFIG)
