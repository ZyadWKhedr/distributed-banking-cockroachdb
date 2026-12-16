class ApiFault(Exception):
    http_status = 500
    error_code = "internal_error"

    def __init__(self, message: str, extra_headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.extra_headers = extra_headers or {}


class AccountMissing(ApiFault):
    http_status = 404
    error_code = "account_not_found"


class TransferMissing(ApiFault):
    http_status = 404
    error_code = "transfer_not_found"


class AccountNotActive(ApiFault):
    http_status = 422
    error_code = "account_not_active"


class CurrencyClash(ApiFault):
    http_status = 422
    error_code = "currency_mismatch"


class FundsShortfall(ApiFault):
    http_status = 422
    error_code = "insufficient_funds"


class IdempotencyKeyReused(ApiFault):
    http_status = 409
    error_code = "idempotency_key_reused"


class IdempotencyKeyBusy(ApiFault):
    http_status = 409
    error_code = "idempotency_key_in_progress"


class IdempotencyKeyExpired(ApiFault):
    http_status = 409
    error_code = "idempotency_key_expired"


class StateChangeRefused(ApiFault):
    http_status = 409
    error_code = "state_change_refused"


class NotAuthenticated(ApiFault):
    http_status = 401
    error_code = "not_authenticated"


class TransactionAbandoned(ApiFault):
    http_status = 503
    error_code = "transaction_retry_exhausted"


class StoreUnreachable(ApiFault):
    http_status = 503
    error_code = "database_unavailable"
