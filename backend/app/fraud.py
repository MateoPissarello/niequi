import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from boto3.dynamodb.conditions import Key
from fastapi import status

from app.config import Settings
from app.logging_utils import correlation_id_ctx, log_event


@dataclass(frozen=True)
class FraudDecision:
    allowed: bool
    rule_code: str | None = None
    http_status: int = status.HTTP_200_OK
    flagged: bool = False
    detail: str | None = None


def evaluate_fraud_rules(
    *,
    transactions_table,
    wallet_id: str,
    amount_cop: int,
    operation_type: Literal["CASH_IN", "CASH_OUT", "TRANSFER_OUT"],
    settings: Settings,
    now: datetime | None = None,
) -> FraudDecision:
    """Evaluate 3 pre-approval fraud rules in COP before mutating balances."""
    current_time = now or datetime.now(UTC)

    # Rule 1: Maximum single transaction amount
    if amount_cop > settings.max_tx_amount_cop:
        return FraudDecision(
            allowed=False,
            rule_code="RULE_MAX_TX_AMOUNT",
            http_status=status.HTTP_403_FORBIDDEN,
            flagged=False,
            detail=(
                f"Operation rejected by fraud rule: amount {amount_cop} COP exceeds "
                f"single transaction limit ({settings.max_tx_amount_cop} COP)."
            ),
        )

    # Query recent transactions in the longest needed window (60 min default)
    window_start = current_time - timedelta(minutes=settings.window_minutes)
    velocity_start = current_time - timedelta(seconds=settings.velocity_window_seconds)
    earliest_iso = min(window_start, velocity_start).isoformat()

    response = transactions_table.query(
        KeyConditionExpression=Key("wallet_id").eq(wallet_id) & Key("sk").gte(earliest_iso),
        ConsistentRead=True,
    )
    recent_items = response.get("Items", [])

    # Rule 3: Abnormal velocity (count of operations in short window)
    velocity_start_iso = velocity_start.isoformat()
    recent_velocity_count = sum(
        1
        for item in recent_items
        if item.get("created_at", "") >= velocity_start_iso
        and item.get("type") in {"CASH_IN", "CASH_OUT", "TRANSFER_OUT"}
    )
    if recent_velocity_count >= settings.velocity_max_ops:
        return FraudDecision(
            allowed=False,
            rule_code="RULE_VELOCITY_ANOMALY",
            http_status=status.HTTP_429_TOO_MANY_REQUESTS,
            flagged=True,
            detail=(
                f"Operation rejected and flagged by fraud rule: velocity limit "
                f"({settings.velocity_max_ops} ops / {settings.velocity_window_seconds}s) exceeded."
            ),
        )

    # Rule 2: Cumulative outgoing amount per time window (transfers + cash-outs)
    if operation_type in {"CASH_OUT", "TRANSFER_OUT"}:
        window_start_iso = window_start.isoformat()
        outgoing_sum = sum(
            int(item.get("amount_cop", 0))
            for item in recent_items
            if item.get("created_at", "") >= window_start_iso
            and item.get("status") == "COMPLETED"
            and item.get("type") in {"CASH_OUT", "TRANSFER_OUT"}
        )
        if outgoing_sum + amount_cop > settings.window_amount_limit_cop:
            return FraudDecision(
                allowed=False,
                rule_code="RULE_WINDOW_AMOUNT_LIMIT",
                http_status=status.HTTP_403_FORBIDDEN,
                flagged=True,
                detail=(
                    f"Operation rejected by fraud rule: cumulative outgoing amount "
                    f"({outgoing_sum + amount_cop} COP) exceeds window limit "
                    f"({settings.window_amount_limit_cop} COP / {settings.window_minutes}m)."
                ),
            )

    return FraudDecision(allowed=True)


def record_fraud_rejection(
    *,
    transactions_table,
    wallet_id: str,
    actor_user_id: str,
    operation_type: Literal["CASH_IN", "CASH_OUT", "TRANSFER_OUT"],
    amount_cop: int,
    idempotency_key: str,
    decision: FraudDecision,
    counterparty_wallet_id: str | None = None,
) -> dict:
    """Persist rejected attempt (append-only) to trigger DynamoDB Streams fraud pipeline."""
    now_iso = datetime.now(UTC).isoformat()
    tx_id = f"TX-{uuid.uuid4().hex[:12].upper()}"
    item = {
        "wallet_id": wallet_id,
        "sk": f"{now_iso}#{tx_id}",
        "transaction_id": tx_id,
        "actor_user_id": actor_user_id,
        "type": operation_type,
        "amount_cop": amount_cop,
        "currency": "COP",
        "status": "REJECTED_FRAUD",
        "reason_code": decision.rule_code,
        "flagged": decision.flagged,
        "idempotency_key": idempotency_key,
        "correlation_id": correlation_id_ctx.get(),
        "created_at": now_iso,
    }
    if counterparty_wallet_id:
        item["counterparty_wallet_id"] = counterparty_wallet_id

    transactions_table.put_item(Item=item)
    log_event(
        "fraud_rule_triggered",
        level=logging.WARNING,
        wallet_id=wallet_id,
        user_id=actor_user_id,
        operation_type=operation_type,
        amount_cop=amount_cop,
        fraud_rule=decision.rule_code,
        flagged=decision.flagged,
        transaction_id=tx_id,
    )
    return item
