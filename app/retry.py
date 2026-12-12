import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from .errors import StoreUnreachable, TransactionAbandoned

Outcome = TypeVar("Outcome")

CERTAIN_ABORT_CODES = frozenset({"40001", "40P01"})
COMMIT_OUTCOME_UNKNOWN = "40003"
UNIQUE_COLLISION = "23505"


@dataclass(frozen=True)
class BackoffPlan:
    attempt_budget: int
    seed_seconds: float
    cap_seconds: float

    def pause_after(self, failed_attempt: int) -> float:
        ceiling = min(self.cap_seconds, self.seed_seconds * (2 ** (failed_attempt - 1)))
        return random.uniform(0, ceiling)


@dataclass(frozen=True)
class Settled(Generic[Outcome]):
    value: Outcome
    attempts: int


class TransactionGateway:
    def __init__(
        self,
        pool: ConnectionPool,
        plan: BackoffPlan,
        napper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._pool = pool
        self._plan = plan
        self._napper = napper

    def run(
        self,
        unit_of_work: Callable[[psycopg.Connection[Any]], Outcome],
        *,
        replay_safe: bool,
        transient_codes: frozenset[str] = frozenset(),
    ) -> Settled[Outcome]:
        attempt_number = 0
        while True:
            attempt_number += 1
            commit_in_flight = False
            try:
                with self._pool.connection() as live_link, live_link.transaction():
                    produced = unit_of_work(live_link)
                    commit_in_flight = True
                return Settled(produced, attempt_number)
            except PoolTimeout as starvation:
                raise StoreUnreachable(
                    "No database connection became available in time",
                    {"Retry-After": "1"},
                ) from starvation
            except psycopg.Error as failure:
                if not self._deserves_rerun(failure, commit_in_flight, replay_safe, transient_codes):
                    raise
                if attempt_number >= self._plan.attempt_budget:
                    raise TransactionAbandoned(
                        f"Transaction gave up after {attempt_number} attempts "
                        f"(last error: {failure.sqlstate or type(failure).__name__})",
                        {"Retry-After": "1"},
                    ) from failure
                self._napper(self._plan.pause_after(attempt_number))

    @staticmethod
    def _deserves_rerun(
        failure: psycopg.Error,
        commit_in_flight: bool,
        replay_safe: bool,
        transient_codes: frozenset[str],
    ) -> bool:
        state_code = failure.sqlstate
        if state_code in CERTAIN_ABORT_CODES or state_code in transient_codes:
            return True
        if state_code != COMMIT_OUTCOME_UNKNOWN and not isinstance(failure, psycopg.OperationalError):
            return False
        return replay_safe or not commit_in_flight
