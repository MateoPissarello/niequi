from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False)

    app_name: str = "Nequi Digital Wallet API"
    environment: str = "dev"
    aws_region: str = "us-east-2"

    wallets_table: str = "nequi-wallets"
    transactions_table: str = "nequi-transactions"
    idempotency_table: str = "nequi-idempotency"

    # Cognito JWT verification (offline via JWKS injected by Terraform)
    cognito_issuer: str = ""
    cognito_client_id: str = ""
    cognito_jwks_json: str = ""

    # Fraud rules thresholds (COP, integer pesos)
    max_tx_amount_cop: int = 2_000_000
    window_amount_limit_cop: int = 5_000_000
    window_minutes: int = 60
    velocity_max_ops: int = 5
    velocity_window_seconds: int = 60

    # Idempotency TTL (24 hours)
    idempotency_ttl_seconds: int = 86_400


@lru_cache
def get_settings() -> Settings:
    return Settings()
