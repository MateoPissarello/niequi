import json
import time
from collections.abc import Generator

import boto3
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from moto import mock_aws

from app.config import get_settings
from app.dynamodb import get_dynamodb_client, get_dynamodb_resource
from app.main import app


@pytest.fixture(scope="session")
def rsa_keypair() -> tuple[rsa.RSAPrivateKey, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = "test-kid-1"
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    jwks_json = json.dumps({"keys": [public_jwk]})
    return private_key, jwks_json


@pytest.fixture
def make_jwt(rsa_keypair):
    private_key, _ = rsa_keypair

    def _factory(
        sub: str,
        email: str = "user@nequi.test",
        claim_use: str = "id",
        aud: str = "test-client-id",
        iss: str = "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_test",
    ) -> str:
        now = int(time.time())
        payload = {
            "sub": sub,
            "email": email,
            "token_use": claim_use,
            "aud": aud,
            "iss": iss,
            "iat": now,
            "exp": now + 3600,
        }
        return jwt.encode(
            payload,
            private_key,
            algorithm="RS256",
            headers={"kid": "test-kid-1"},
        )

    return _factory


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    rsa_keypair,
) -> Generator[TestClient, None, None]:
    _, jwks_json = rsa_keypair
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("WALLETS_TABLE", "nequi-wallets")
    monkeypatch.setenv("TRANSACTIONS_TABLE", "nequi-transactions")
    monkeypatch.setenv("IDEMPOTENCY_TABLE", "nequi-idempotency")
    monkeypatch.setenv(
        "COGNITO_ISSUER",
        "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_test",
    )
    monkeypatch.setenv("COGNITO_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("COGNITO_JWKS_JSON", jwks_json)

    get_settings.cache_clear()
    get_dynamodb_client.cache_clear()
    get_dynamodb_resource.cache_clear()

    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-2")
        ddb.create_table(
            TableName="nequi-wallets",
            KeySchema=[{"AttributeName": "wallet_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "wallet_id", "AttributeType": "S"},
                {"AttributeName": "owner_id", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "owner-index",
                    "KeySchema": [{"AttributeName": "owner_id", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName="nequi-transactions",
            KeySchema=[
                {"AttributeName": "wallet_id", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "wallet_id", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName="nequi-idempotency",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )

        with TestClient(app) as test_client:
            yield test_client

    get_settings.cache_clear()
    get_dynamodb_client.cache_clear()
    get_dynamodb_resource.cache_clear()
