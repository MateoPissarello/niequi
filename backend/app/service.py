import hashlib
import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from boto3.dynamodb.conditions import Key
from fastapi import HTTPException, status

from app.config import Settings
from app.fraud import evaluate_fraud_rules, record_fraud_rejection
from app.logging_utils import correlation_id_ctx, log_event
from app.schemas import (
    CashInRequest,
    CashOutRequest,
    TransactionHistoryResponse,
    TransactionResponse,
    TransferRequest,
    WalletResponse,
)


def _compute_request_hash(operation: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"op": operation, "payload": payload}, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_idempotency(
    idempotency_table,
    user_id: str,
    idempotency_key: str,
    request_hash: str,
) -> dict[str, Any] | None:
    pk = f"{user_id}#{idempotency_key}"
    resp = idempotency_table.get_item(Key={"pk": pk}, ConsistentRead=True)
    existing = resp.get("Item")
    if not existing:
        return None
    if existing.get("request_hash") != request_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key already used with a different request payload.",
        )
    return json.loads(existing["response_body"])


def _idempotency_put_item(
    *,
    table_name: str,
    user_id: str,
    idempotency_key: str,
    request_hash: str,
    response_payload: dict[str, Any],
    ttl_seconds: int,
) -> dict[str, Any]:
    expires_at = int(time.time()) + ttl_seconds
    return {
        "Put": {
            "TableName": table_name,
            "Item": {
                "pk": {"S": f"{user_id}#{idempotency_key}"},
                "request_hash": {"S": request_hash},
                "status_code": {"N": "201"},
                "response_body": {"S": json.dumps(response_payload)},
                "ttl": {"N": str(expires_at)},
            },
            "ConditionExpression": "attribute_not_exists(pk)",
        }
    }


def _tx_to_dynamodb_item(tx: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "wallet_id": {"S": tx["wallet_id"]},
        "sk": {"S": tx["sk"]},
        "transaction_id": {"S": tx["transaction_id"]},
        "actor_user_id": {"S": tx["actor_user_id"]},
        "type": {"S": tx["type"]},
        "amount_cop": {"N": str(tx["amount_cop"])},
        "currency": {"S": "COP"},
        "status": {"S": tx["status"]},
        "idempotency_key": {"S": tx["idempotency_key"]},
        "correlation_id": {"S": tx["correlation_id"]},
        "created_at": {"S": tx["created_at"]},
    }
    if tx.get("counterparty_wallet_id"):
        item["counterparty_wallet_id"] = {"S": tx["counterparty_wallet_id"]}
    if tx.get("balance_after_cop") is not None:
        item["balance_after_cop"] = {"N": str(tx["balance_after_cop"])}
    return item


class WalletService:
    def __init__(self, ddb_client, ddb_resource, settings: Settings) -> None:
        self.ddb_client = ddb_client
        self.ddb_resource = ddb_resource
        self.settings = settings
        self.wallets_table = ddb_resource.Table(settings.wallets_table)
        self.transactions_table = ddb_resource.Table(settings.transactions_table)
        self.idempotency_table = ddb_resource.Table(settings.idempotency_table)

    def _get_wallet_by_owner(self, owner_id: str) -> dict[str, Any] | None:
        resp = self.wallets_table.query(
            IndexName="owner-index",
            KeyConditionExpression=Key("owner_id").eq(owner_id),
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None
        wallet_id = items[0]["wallet_id"]
        strong = self.wallets_table.get_item(
            Key={"wallet_id": wallet_id},
            ConsistentRead=True,
        )
        return strong.get("Item")

    def _require_owner_wallet(self, owner_id: str) -> dict[str, Any]:
        wallet = self._get_wallet_by_owner(owner_id)
        if not wallet:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Wallet not found for authenticated user.",
            )
        if wallet.get("owner_id") != owner_id:
            log_event("authz_bola_blocked", user_id=owner_id, wallet_id=wallet.get("wallet_id"))
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: wallet does not belong to authenticated user.",
            )
        return wallet

    def create_wallet(self, owner_id: str) -> WalletResponse:
        existing = self._get_wallet_by_owner(owner_id)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User already has a wallet.",
            )

        now_iso = datetime.now(UTC).isoformat()
        wallet_id = f"NEQ-{uuid.uuid4().hex[:8].upper()}"
        item = {
            "wallet_id": wallet_id,
            "owner_id": owner_id,
            "balance_cop": 0,
            "currency": "COP",
            "created_at": now_iso,
        }
        self.wallets_table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(wallet_id)",
        )
        log_event("wallet_created", user_id=owner_id, wallet_id=wallet_id)
        return WalletResponse(**item)

    def get_my_wallet(self, owner_id: str) -> WalletResponse:
        wallet = self._require_owner_wallet(owner_id)
        return WalletResponse(
            wallet_id=wallet["wallet_id"],
            owner_id=wallet["owner_id"],
            balance_cop=int(wallet["balance_cop"]),
            currency="COP",
            created_at=wallet["created_at"],
        )

    def get_wallet_by_id(self, wallet_id: str, owner_id: str) -> WalletResponse:
        """Explicit ownership check to enforce anti-BOLA/IDOR (OWASP API1)."""
        resp = self.wallets_table.get_item(Key={"wallet_id": wallet_id}, ConsistentRead=True)
        wallet = resp.get("Item")
        if not wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        if wallet.get("owner_id") != owner_id:
            log_event("authz_bola_blocked", user_id=owner_id, target_wallet_id=wallet_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: cannot access another user's wallet.",
            )
        return WalletResponse(
            wallet_id=wallet["wallet_id"],
            owner_id=wallet["owner_id"],
            balance_cop=int(wallet["balance_cop"]),
            currency="COP",
            created_at=wallet["created_at"],
        )

    def cash_in(
        self,
        owner_id: str,
        req: CashInRequest,
        idempotency_key: str,
    ) -> TransactionResponse:
        request_hash = _compute_request_hash("CASH_IN", req.model_dump())
        cached = _check_idempotency(self.idempotency_table, owner_id, idempotency_key, request_hash)
        if cached is not None:
            return TransactionResponse(**cached)

        wallet = self._require_owner_wallet(owner_id)
        wallet_id = wallet["wallet_id"]

        decision = evaluate_fraud_rules(
            transactions_table=self.transactions_table,
            wallet_id=wallet_id,
            amount_cop=req.amount_cop,
            operation_type="CASH_IN",
            settings=self.settings,
        )
        if not decision.allowed:
            record_fraud_rejection(
                transactions_table=self.transactions_table,
                wallet_id=wallet_id,
                actor_user_id=owner_id,
                operation_type="CASH_IN",
                amount_cop=req.amount_cop,
                idempotency_key=idempotency_key,
                decision=decision,
            )
            raise HTTPException(status_code=decision.http_status, detail=decision.detail)

        now_iso = datetime.now(UTC).isoformat()
        tx_id = f"TX-{uuid.uuid4().hex[:12].upper()}"
        new_balance = int(wallet["balance_cop"]) + req.amount_cop
        tx_record = {
            "transaction_id": tx_id,
            "wallet_id": wallet_id,
            "sk": f"{now_iso}#{tx_id}",
            "actor_user_id": owner_id,
            "type": "CASH_IN",
            "amount_cop": req.amount_cop,
            "currency": "COP",
            "status": "COMPLETED",
            "reason_code": None,
            "counterparty_wallet_id": None,
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id_ctx.get(),
            "created_at": now_iso,
            "balance_after_cop": new_balance,
        }
        response_model = TransactionResponse(**tx_record)

        try:
            self.ddb_client.transact_write_items(
                TransactItems=[
                    _idempotency_put_item(
                        table_name=self.settings.idempotency_table,
                        user_id=owner_id,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        response_payload=response_model.model_dump(),
                        ttl_seconds=self.settings.idempotency_ttl_seconds,
                    ),
                    {
                        "Update": {
                            "TableName": self.settings.wallets_table,
                            "Key": {"wallet_id": {"S": wallet_id}},
                            "UpdateExpression": "SET balance_cop = balance_cop + :amt",
                            "ConditionExpression": (
                                "attribute_exists(wallet_id) AND owner_id = :owner"
                            ),
                            "ExpressionAttributeValues": {
                                ":amt": {"N": str(req.amount_cop)},
                                ":owner": {"S": owner_id},
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.settings.transactions_table,
                            "Item": _tx_to_dynamodb_item(tx_record),
                        }
                    },
                ]
            )
        except self.ddb_client.exceptions.TransactionCanceledException as exc:
            replay = _check_idempotency(
                self.idempotency_table, owner_id, idempotency_key, request_hash
            )
            if replay is not None:
                return TransactionResponse(**replay)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cash-in transaction canceled due to concurrent state conflict.",
            ) from exc

        log_event(
            "cash_in_completed",
            user_id=owner_id,
            wallet_id=wallet_id,
            amount_cop=req.amount_cop,
            transaction_id=tx_id,
        )
        return response_model

    def cash_out(
        self,
        owner_id: str,
        req: CashOutRequest,
        idempotency_key: str,
    ) -> TransactionResponse:
        request_hash = _compute_request_hash("CASH_OUT", req.model_dump())
        cached = _check_idempotency(self.idempotency_table, owner_id, idempotency_key, request_hash)
        if cached is not None:
            return TransactionResponse(**cached)

        wallet = self._require_owner_wallet(owner_id)
        wallet_id = wallet["wallet_id"]

        if int(wallet["balance_cop"]) < req.amount_cop:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Insufficient funds.",
            )

        decision = evaluate_fraud_rules(
            transactions_table=self.transactions_table,
            wallet_id=wallet_id,
            amount_cop=req.amount_cop,
            operation_type="CASH_OUT",
            settings=self.settings,
        )
        if not decision.allowed:
            record_fraud_rejection(
                transactions_table=self.transactions_table,
                wallet_id=wallet_id,
                actor_user_id=owner_id,
                operation_type="CASH_OUT",
                amount_cop=req.amount_cop,
                idempotency_key=idempotency_key,
                decision=decision,
            )
            raise HTTPException(status_code=decision.http_status, detail=decision.detail)

        now_iso = datetime.now(UTC).isoformat()
        tx_id = f"TX-{uuid.uuid4().hex[:12].upper()}"
        new_balance = int(wallet["balance_cop"]) - req.amount_cop
        tx_record = {
            "transaction_id": tx_id,
            "wallet_id": wallet_id,
            "sk": f"{now_iso}#{tx_id}",
            "actor_user_id": owner_id,
            "type": "CASH_OUT",
            "amount_cop": req.amount_cop,
            "currency": "COP",
            "status": "COMPLETED",
            "reason_code": None,
            "counterparty_wallet_id": None,
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id_ctx.get(),
            "created_at": now_iso,
            "balance_after_cop": new_balance,
        }
        response_model = TransactionResponse(**tx_record)

        try:
            self.ddb_client.transact_write_items(
                TransactItems=[
                    _idempotency_put_item(
                        table_name=self.settings.idempotency_table,
                        user_id=owner_id,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        response_payload=response_model.model_dump(),
                        ttl_seconds=self.settings.idempotency_ttl_seconds,
                    ),
                    {
                        "Update": {
                            "TableName": self.settings.wallets_table,
                            "Key": {"wallet_id": {"S": wallet_id}},
                            "UpdateExpression": "SET balance_cop = balance_cop - :amt",
                            "ConditionExpression": (
                                "attribute_exists(wallet_id) AND owner_id = :owner "
                                "AND balance_cop >= :amt"
                            ),
                            "ExpressionAttributeValues": {
                                ":amt": {"N": str(req.amount_cop)},
                                ":owner": {"S": owner_id},
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.settings.transactions_table,
                            "Item": _tx_to_dynamodb_item(tx_record),
                        }
                    },
                ]
            )
        except self.ddb_client.exceptions.TransactionCanceledException as exc:
            replay = _check_idempotency(
                self.idempotency_table, owner_id, idempotency_key, request_hash
            )
            if replay is not None:
                return TransactionResponse(**replay)
            reasons = exc.response.get("CancellationReasons", [])
            if len(reasons) > 1 and reasons[1].get("Code") == "ConditionalCheckFailed":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Insufficient funds.",
                ) from exc
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cash-out transaction canceled.",
            ) from exc

        log_event(
            "cash_out_completed",
            user_id=owner_id,
            wallet_id=wallet_id,
            amount_cop=req.amount_cop,
            transaction_id=tx_id,
        )
        return response_model

    def transfer(
        self,
        owner_id: str,
        req: TransferRequest,
        idempotency_key: str,
    ) -> TransactionResponse:
        request_hash = _compute_request_hash("TRANSFER", req.model_dump())
        cached = _check_idempotency(self.idempotency_table, owner_id, idempotency_key, request_hash)
        if cached is not None:
            return TransactionResponse(**cached)

        source_wallet = self._require_owner_wallet(owner_id)
        source_id = source_wallet["wallet_id"]
        dest_id = req.destination_wallet_id

        if source_id == dest_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot transfer to the same wallet.",
            )

        if int(source_wallet["balance_cop"]) < req.amount_cop:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Insufficient funds.",
            )

        decision = evaluate_fraud_rules(
            transactions_table=self.transactions_table,
            wallet_id=source_id,
            amount_cop=req.amount_cop,
            operation_type="TRANSFER_OUT",
            settings=self.settings,
        )
        if not decision.allowed:
            record_fraud_rejection(
                transactions_table=self.transactions_table,
                wallet_id=source_id,
                actor_user_id=owner_id,
                operation_type="TRANSFER_OUT",
                amount_cop=req.amount_cop,
                idempotency_key=idempotency_key,
                decision=decision,
                counterparty_wallet_id=dest_id,
            )
            raise HTTPException(status_code=decision.http_status, detail=decision.detail)

        now_iso = datetime.now(UTC).isoformat()
        tx_id = f"TX-{uuid.uuid4().hex[:12].upper()}"
        new_source_balance = int(source_wallet["balance_cop"]) - req.amount_cop

        tx_out = {
            "transaction_id": tx_id,
            "wallet_id": source_id,
            "sk": f"{now_iso}#{tx_id}",
            "actor_user_id": owner_id,
            "type": "TRANSFER_OUT",
            "amount_cop": req.amount_cop,
            "currency": "COP",
            "status": "COMPLETED",
            "reason_code": None,
            "counterparty_wallet_id": dest_id,
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id_ctx.get(),
            "created_at": now_iso,
            "balance_after_cop": new_source_balance,
        }
        tx_in = {
            "transaction_id": tx_id,
            "wallet_id": dest_id,
            "sk": f"{now_iso}#{tx_id}",
            "actor_user_id": owner_id,
            "type": "TRANSFER_IN",
            "amount_cop": req.amount_cop,
            "currency": "COP",
            "status": "COMPLETED",
            "reason_code": None,
            "counterparty_wallet_id": source_id,
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id_ctx.get(),
            "created_at": now_iso,
            "balance_after_cop": None,
        }
        response_model = TransactionResponse(**tx_out)

        try:
            self.ddb_client.transact_write_items(
                TransactItems=[
                    _idempotency_put_item(
                        table_name=self.settings.idempotency_table,
                        user_id=owner_id,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        response_payload=response_model.model_dump(),
                        ttl_seconds=self.settings.idempotency_ttl_seconds,
                    ),
                    {
                        "Update": {
                            "TableName": self.settings.wallets_table,
                            "Key": {"wallet_id": {"S": source_id}},
                            "UpdateExpression": "SET balance_cop = balance_cop - :amt",
                            "ConditionExpression": (
                                "attribute_exists(wallet_id) AND owner_id = :owner "
                                "AND balance_cop >= :amt"
                            ),
                            "ExpressionAttributeValues": {
                                ":amt": {"N": str(req.amount_cop)},
                                ":owner": {"S": owner_id},
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.settings.wallets_table,
                            "Key": {"wallet_id": {"S": dest_id}},
                            "UpdateExpression": "SET balance_cop = balance_cop + :amt",
                            "ConditionExpression": "attribute_exists(wallet_id)",
                            "ExpressionAttributeValues": {
                                ":amt": {"N": str(req.amount_cop)},
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.settings.transactions_table,
                            "Item": _tx_to_dynamodb_item(tx_out),
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.settings.transactions_table,
                            "Item": _tx_to_dynamodb_item(tx_in),
                        }
                    },
                ]
            )
        except self.ddb_client.exceptions.TransactionCanceledException as exc:
            replay = _check_idempotency(
                self.idempotency_table, owner_id, idempotency_key, request_hash
            )
            if replay is not None:
                return TransactionResponse(**replay)
            reasons = exc.response.get("CancellationReasons", [])
            if len(reasons) > 1 and reasons[1].get("Code") == "ConditionalCheckFailed":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Insufficient funds.",
                ) from exc
            if len(reasons) > 2 and reasons[2].get("Code") == "ConditionalCheckFailed":
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Destination wallet not found.",
                ) from exc
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Transfer canceled due to concurrent state conflict.",
            ) from exc

        log_event(
            "transfer_completed",
            user_id=owner_id,
            source_wallet_id=source_id,
            destination_wallet_id=dest_id,
            amount_cop=req.amount_cop,
            transaction_id=tx_id,
        )
        return response_model

    def list_transactions(self, owner_id: str, limit: int = 50) -> TransactionHistoryResponse:
        wallet = self._require_owner_wallet(owner_id)
        wallet_id = wallet["wallet_id"]
        resp = self.transactions_table.query(
            KeyConditionExpression=Key("wallet_id").eq(wallet_id),
            ScanIndexForward=False,
            Limit=limit,
            ConsistentRead=True,
        )
        transactions = [
            TransactionResponse(
                transaction_id=item["transaction_id"],
                wallet_id=item["wallet_id"],
                type=item["type"],
                amount_cop=int(item["amount_cop"]),
                currency="COP",
                status=item["status"],
                reason_code=item.get("reason_code"),
                counterparty_wallet_id=item.get("counterparty_wallet_id"),
                correlation_id=item.get("correlation_id", "-"),
                created_at=item["created_at"],
                balance_after_cop=(
                    int(item["balance_after_cop"])
                    if item.get("balance_after_cop") is not None
                    else None
                ),
            )
            for item in resp.get("Items", [])
        ]
        return TransactionHistoryResponse(wallet_id=wallet_id, transactions=transactions)
