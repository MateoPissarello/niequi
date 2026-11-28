from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictInputModel(BaseModel):
    """Reject unknown fields to mitigate OWASP API3 (Mass Assignment / BOPLA)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    environment: str


class WalletResponse(BaseModel):
    wallet_id: str
    owner_id: str
    balance_cop: int
    currency: Literal["COP"] = "COP"
    created_at: str


class CashInRequest(StrictInputModel):
    amount_cop: int = Field(gt=0, le=50_000_000, description="Monto en pesos colombianos (COP)")
    payment_reference: str = Field(
        default="SIMULATED_PSE",
        min_length=3,
        max_length=64,
        description="Referencia de pasarela simulada",
    )


class CashOutRequest(StrictInputModel):
    amount_cop: int = Field(gt=0, le=50_000_000, description="Monto a retirar en COP")
    destination_account: str = Field(
        default="BANK_ACCOUNT_SIMULATED",
        min_length=3,
        max_length=64,
    )


class TransferRequest(StrictInputModel):
    destination_wallet_id: str = Field(
        min_length=4,
        max_length=64,
        pattern=r"^NEQ-[A-Z0-9]+$",
        description="ID de la billetera destino (ej. NEQ-A1B2C3D4)",
    )
    amount_cop: int = Field(gt=0, le=50_000_000, description="Monto a transferir en COP")
    description: str = Field(default="Transferencia Nequi", max_length=140)


class TransactionResponse(BaseModel):
    transaction_id: str
    wallet_id: str
    type: Literal["CASH_IN", "CASH_OUT", "TRANSFER_OUT", "TRANSFER_IN"]
    amount_cop: int
    currency: Literal["COP"] = "COP"
    status: Literal["COMPLETED", "REJECTED_FRAUD"]
    reason_code: str | None = None
    counterparty_wallet_id: str | None = None
    correlation_id: str
    created_at: str
    balance_after_cop: int | None = None


class TransactionHistoryResponse(BaseModel):
    wallet_id: str
    transactions: list[TransactionResponse]
