import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status

from app.auth import CurrentUserDep
from app.config import Settings, get_settings
from app.dynamodb import get_dynamodb_client, get_dynamodb_resource
from app.logging_utils import correlation_id_ctx, log_event
from app.schemas import (
    CashInRequest,
    CashOutRequest,
    HealthResponse,
    TransactionHistoryResponse,
    TransactionResponse,
    TransferRequest,
    WalletResponse,
)
from app.service import WalletService

app = FastAPI(
    title="Nequi Digital Wallet API",
    version="1.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)


@app.middleware("http")
async def correlation_and_security_headers_middleware(request: Request, call_next):
    corr_id = request.headers.get("X-Correlation-Id") or f"corr-{uuid.uuid4().hex[:12]}"
    token = correlation_id_ctx.set(corr_id)
    start = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        correlation_id_ctx.reset(token)

    response.headers["X-Correlation-Id"] = corr_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"

    log_event(
        "http_request",
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        latency_ms=elapsed_ms,
        correlation_id=corr_id,
    )
    return response


def get_wallet_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> WalletService:
    return WalletService(
        ddb_client=get_dynamodb_client(),
        ddb_resource=get_dynamodb_resource(),
        settings=settings,
    )


WalletServiceDep = Annotated[WalletService, Depends(get_wallet_service)]


def require_idempotency_key(
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=8, max_length=128),
    ] = None,
) -> str:
    if not idempotency_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required Idempotency-Key header.",
        )
    return idempotency_key


IdempotencyKeyDep = Annotated[str, Depends(require_idempotency_key)]

api_router = APIRouter(prefix="/api", tags=["wallet"])


@api_router.get("/health")
def health_check(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.environment,
    )


@api_router.post("/wallets", status_code=status.HTTP_201_CREATED)
def create_wallet(user: CurrentUserDep, service: WalletServiceDep) -> WalletResponse:
    return service.create_wallet(owner_id=user.sub)


@api_router.get("/wallets/me")
def get_my_wallet(user: CurrentUserDep, service: WalletServiceDep) -> WalletResponse:
    return service.get_my_wallet(owner_id=user.sub)


@api_router.get("/wallets/{wallet_id}")
def get_wallet_by_id(
    wallet_id: str,
    user: CurrentUserDep,
    service: WalletServiceDep,
) -> WalletResponse:
    return service.get_wallet_by_id(wallet_id=wallet_id, owner_id=user.sub)


@api_router.post("/wallets/me/cash-in", status_code=status.HTTP_201_CREATED)
def cash_in(
    req: CashInRequest,
    user: CurrentUserDep,
    service: WalletServiceDep,
    idempotency_key: IdempotencyKeyDep,
) -> TransactionResponse:
    return service.cash_in(owner_id=user.sub, req=req, idempotency_key=idempotency_key)


@api_router.post("/wallets/me/cash-out", status_code=status.HTTP_201_CREATED)
def cash_out(
    req: CashOutRequest,
    user: CurrentUserDep,
    service: WalletServiceDep,
    idempotency_key: IdempotencyKeyDep,
) -> TransactionResponse:
    return service.cash_out(owner_id=user.sub, req=req, idempotency_key=idempotency_key)


@api_router.post("/wallets/me/transfers", status_code=status.HTTP_201_CREATED)
def transfer(
    req: TransferRequest,
    user: CurrentUserDep,
    service: WalletServiceDep,
    idempotency_key: IdempotencyKeyDep,
) -> TransactionResponse:
    return service.transfer(owner_id=user.sub, req=req, idempotency_key=idempotency_key)


@api_router.get("/wallets/me/transactions")
def list_transactions(
    user: CurrentUserDep,
    service: WalletServiceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TransactionHistoryResponse:
    return service.list_transactions(owner_id=user.sub, limit=limit)


@api_router.post("/debug/error", include_in_schema=False)
def simulate_server_error(
    user: CurrentUserDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    if settings.environment != "dev":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )
    log_event("simulated_server_error", user_id=user.sub)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Simulated internal server error for observability verification.",
    )


app.include_router(api_router)
