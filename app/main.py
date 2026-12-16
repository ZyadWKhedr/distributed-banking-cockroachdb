from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
import secrets
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import accounts, transfers
from .dashboard import router as dashboard_router
from .database import build_pool, pool_snapshot
from .errors import ApiFault, NotAuthenticated
from .retry import UNIQUE_COLLISION, BackoffPlan, TransactionGateway
from .schemas import (
    AccountOpening,
    AccountState,
    AccountStateChange,
    AccountView,
    BookTotals,
    ClusterPulse,
    ErrorEnvelope,
    LedgerLine,
    TransferOrder,
    TransferReceipt,
    TransferSummary,
)
from .settings import load_knobs

ATTEMPTS_HEADER = "X-Transaction-Attempts"
REPLAY_HEADER = "Idempotent-Replayed"
FAULT_RESPONSES: dict[int | str, dict[str, Any]] = {
    status_code: {"model": ErrorEnvelope} for status_code in (404, 409, 422, 503)
}


@asynccontextmanager
async def lifespan(service: FastAPI) -> AsyncIterator[None]:
    knobs = load_knobs()
    pool = build_pool(knobs)
    pool.open(wait=False)
    service.state.pool = pool
    service.state.gateway = TransactionGateway(
        pool,
        BackoffPlan(
            attempt_budget=knobs.attempt_budget,
            seed_seconds=knobs.backoff_seed_seconds,
            cap_seconds=knobs.backoff_cap_seconds,
        ),
    )
    try:
        yield
    finally:
        await run_in_threadpool(pool.close)


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> None:
    """Enforced only when BANK_API_KEY is set. /health stays open for monitoring."""
    expected = os.getenv("BANK_API_KEY")
    if not expected or request.url.path == "/health":
        return
    if not secrets.compare_digest((x_api_key or "").encode(), expected.encode()):
        raise NotAuthenticated("Missing or wrong X-API-Key header")


app = FastAPI(
    dependencies=[Depends(require_api_key)],
    title="Distributed Banking API",
    version="1.0.0",
    description="Money transfers on a CockroachDB cluster with serializable transactions and automatic retries.",
    lifespan=lifespan,
)


def current_gateway(request: Request) -> TransactionGateway:
    gateway: TransactionGateway = request.app.state.gateway
    return gateway


Gateway = Annotated[TransactionGateway, Depends(current_gateway)]
PageSize = Annotated[int, Query(ge=1, le=500)]


def _envelope(status_code: int, error_code: str, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error_code, "detail": detail},
        headers=headers,
    )


@app.exception_handler(ApiFault)
async def api_fault_handler(request: Request, fault: ApiFault) -> JSONResponse:
    return _envelope(fault.http_status, fault.error_code, fault.message, fault.extra_headers)


@app.exception_handler(psycopg.errors.CheckViolation)
async def check_violation_handler(request: Request, fault: psycopg.Error) -> JSONResponse:
    return _envelope(422, "constraint_violation", fault.diag.message_primary or "Check constraint violated")


@app.exception_handler(psycopg.errors.ForeignKeyViolation)
async def foreign_key_handler(request: Request, fault: psycopg.Error) -> JSONResponse:
    return _envelope(422, "reference_violation", fault.diag.message_primary or "Referenced row does not exist")


@app.exception_handler(psycopg.OperationalError)
async def operational_handler(request: Request, fault: psycopg.Error) -> JSONResponse:
    return _envelope(
        503,
        "database_unavailable",
        f"Database operation failed ({fault.sqlstate or type(fault).__name__})",
        {"Retry-After": "1"},
    )


@app.exception_handler(psycopg.Error)
async def database_error_handler(request: Request, fault: psycopg.Error) -> JSONResponse:
    return _envelope(500, "database_error", f"Unexpected database error ({fault.sqlstate or type(fault).__name__})")


@app.get("/health", response_model=ClusterPulse, responses=FAULT_RESPONSES, tags=["system"])
def health(gateway: Gateway) -> ClusterPulse:
    settled = gateway.run(
        lambda live_link: live_link.execute(
            "SELECT crdb_internal.node_id() AS gateway_node, version() AS server_version"
        ).fetchone(),
        replay_safe=True,
    )
    probe_row = settled.value or {}
    return ClusterPulse(
        status="ok",
        gateway_node=probe_row["gateway_node"],
        server_version=probe_row["server_version"],
        attempts=settled.attempts,
    )


@app.get("/health/pool", tags=["system"])
def pool_health(request: Request) -> dict[str, int]:
    """Connection-pool statistics: size, free connections, waiters, lost connections."""
    return pool_snapshot(request.app.state.pool)


@app.post(
    "/accounts",
    status_code=201,
    response_model=AccountView,
    responses=FAULT_RESPONSES,
    tags=["accounts"],
)
def open_account(opening: AccountOpening, response: Response, gateway: Gateway) -> AccountView:
    settled = gateway.run(
        lambda live_link: accounts.open_account(live_link, opening),
        replay_safe=False,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.get("/accounts", response_model=list[AccountView], responses=FAULT_RESPONSES, tags=["accounts"])
def browse_accounts(
    response: Response,
    gateway: Gateway,
    limit: PageSize = 50,
    after: UUID | None = None,
    status: AccountState | None = None,
) -> list[AccountView]:
    settled = gateway.run(
        lambda live_link: accounts.browse_accounts(live_link, limit, after, status),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.get("/accounts/{account_id}", response_model=AccountView, responses=FAULT_RESPONSES, tags=["accounts"])
def read_account(account_id: Annotated[UUID, Path()], response: Response, gateway: Gateway) -> AccountView:
    settled = gateway.run(
        lambda live_link: accounts.read_account(live_link, account_id),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.patch("/accounts/{account_id}", response_model=AccountView, responses=FAULT_RESPONSES, tags=["accounts"])
def change_account_state(
    account_id: Annotated[UUID, Path()],
    state_change: AccountStateChange,
    response: Response,
    gateway: Gateway,
) -> AccountView:
    settled = gateway.run(
        lambda live_link: accounts.set_account_state(live_link, account_id, state_change.status),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.get(
    "/accounts/{account_id}/transfers",
    response_model=list[TransferSummary],
    responses=FAULT_RESPONSES,
    tags=["accounts"],
)
def account_transfers(
    account_id: Annotated[UUID, Path()],
    response: Response,
    gateway: Gateway,
    limit: PageSize = 50,
) -> list[TransferSummary]:
    settled = gateway.run(
        lambda live_link: accounts.account_transfer_history(live_link, account_id, limit),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.get(
    "/accounts/{account_id}/ledger",
    response_model=list[LedgerLine],
    responses=FAULT_RESPONSES,
    tags=["accounts"],
)
def account_ledger(
    account_id: Annotated[UUID, Path()],
    response: Response,
    gateway: Gateway,
    limit: PageSize = 50,
) -> list[LedgerLine]:
    settled = gateway.run(
        lambda live_link: accounts.account_ledger(live_link, account_id, limit),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.post(
    "/transfers",
    status_code=201,
    response_model=TransferReceipt,
    responses=FAULT_RESPONSES,
    tags=["transfers"],
)
def submit_transfer(
    order: TransferOrder,
    gateway: Gateway,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> JSONResponse:
    settled = gateway.run(
        lambda live_link: transfers.execute_transfer(live_link, idempotency_key, order),
        replay_safe=True,
        transient_codes=frozenset({UNIQUE_COLLISION}),
    )
    verdict = settled.value
    return JSONResponse(
        status_code=verdict.http_status,
        content=verdict.receipt_body,
        headers={
            ATTEMPTS_HEADER: str(settled.attempts),
            REPLAY_HEADER: "true" if verdict.replayed else "false",
        },
    )


@app.get(
    "/transfers/{transfer_id}",
    response_model=TransferReceipt,
    responses=FAULT_RESPONSES,
    tags=["transfers"],
)
def read_transfer(transfer_id: Annotated[UUID, Path()], response: Response, gateway: Gateway) -> TransferReceipt:
    settled = gateway.run(
        lambda live_link: transfers.read_transfer(live_link, transfer_id),
        replay_safe=True,
    )
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


@app.get("/audit/totals", response_model=BookTotals, responses=FAULT_RESPONSES, tags=["system"])
def audit_totals(response: Response, gateway: Gateway) -> BookTotals:
    settled = gateway.run(accounts.book_totals, replay_safe=True)
    response.headers[ATTEMPTS_HEADER] = str(settled.attempts)
    return settled.value


app.include_router(dashboard_router)
