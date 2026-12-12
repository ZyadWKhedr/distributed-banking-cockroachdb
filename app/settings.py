import os
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeKnobs:
    database_url: str
    application_label: str
    pool_floor: int
    pool_ceiling: int
    pool_wait_seconds: float
    attempt_budget: int
    backoff_seed_seconds: float
    backoff_cap_seconds: float


def _read_int(variable_name: str, fallback: int) -> int:
    raw_text = os.getenv(variable_name)
    return int(raw_text) if raw_text else fallback


def _read_float(variable_name: str, fallback: float) -> float:
    raw_text = os.getenv(variable_name)
    return float(raw_text) if raw_text else fallback


def load_knobs() -> RuntimeKnobs:
    return RuntimeKnobs(
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql://root@localhost:26257/banking_db?sslmode=disable",
        ),
        application_label=os.getenv("APPLICATION_LABEL", "banking-api"),
        pool_floor=_read_int("POOL_MIN_SIZE", 2),
        pool_ceiling=_read_int("POOL_MAX_SIZE", 20),
        pool_wait_seconds=_read_float("POOL_TIMEOUT_SECONDS", 10.0),
        attempt_budget=_read_int("TX_MAX_ATTEMPTS", 8),
        backoff_seed_seconds=_read_float("TX_BACKOFF_BASE_SECONDS", 0.02),
        backoff_cap_seconds=_read_float("TX_BACKOFF_CAP_SECONDS", 1.0),
    )
