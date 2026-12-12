from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest
from psycopg_pool import ConnectionPool, PoolTimeout

from app.errors import FundsShortfall, StoreUnreachable, TransactionAbandoned
from app.retry import UNIQUE_COLLISION, BackoffPlan, TransactionGateway


class ScriptedLink:
    def __init__(self, journal: list[str], commit_blowup: Exception | None) -> None:
        self.journal = journal
        self.commit_blowup = commit_blowup

    @contextmanager
    def transaction(self) -> Iterator["ScriptedLink"]:
        self.journal.append("begin")
        try:
            yield self
        except BaseException:
            self.journal.append("rollback")
            raise
        if self.commit_blowup is not None:
            self.journal.append("commit-failed")
            raise self.commit_blowup
        self.journal.append("commit")


class ScriptedPool:
    def __init__(
        self,
        commit_blowups: list[Exception | None] | None = None,
        checkout_blowup: Exception | None = None,
    ) -> None:
        self.journal: list[str] = []
        self.commit_blowups = list(commit_blowups or [])
        self.checkout_blowup = checkout_blowup
        self.checkouts = 0

    @contextmanager
    def connection(self) -> Iterator[ScriptedLink]:
        self.checkouts += 1
        if self.checkout_blowup is not None:
            raise self.checkout_blowup
        planned = self.commit_blowups.pop(0) if self.commit_blowups else None
        yield ScriptedLink(self.journal, planned)


class SleepRecorder:
    def __init__(self) -> None:
        self.naps: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.naps.append(seconds)


def build_gateway(pool: ScriptedPool, budget: int = 5) -> tuple[TransactionGateway, SleepRecorder]:
    recorder = SleepRecorder()
    plan = BackoffPlan(attempt_budget=budget, seed_seconds=0.01, cap_seconds=0.5)
    return TransactionGateway(cast(ConnectionPool, pool), plan, napper=recorder), recorder


def failing_then_passing(failures: list[Exception], payload: Any = "done") -> Any:
    pending = list(failures)

    def unit_of_work(_live_link: Any) -> Any:
        if pending:
            raise pending.pop(0)
        return payload

    return unit_of_work


def test_first_attempt_success_needs_no_retry() -> None:
    pool = ScriptedPool()
    gateway, recorder = build_gateway(pool)
    settled = gateway.run(failing_then_passing([]), replay_safe=False)
    assert settled.value == "done"
    assert settled.attempts == 1
    assert recorder.naps == []
    assert pool.journal == ["begin", "commit"]


def test_serialization_failures_are_retried_until_success() -> None:
    pool = ScriptedPool()
    gateway, recorder = build_gateway(pool)
    conflicts = [psycopg.errors.SerializationFailure("restart transaction") for _ in range(2)]
    settled = gateway.run(failing_then_passing(conflicts), replay_safe=False)
    assert settled.attempts == 3
    assert len(recorder.naps) == 2
    assert pool.checkouts == 3
    assert pool.journal == ["begin", "rollback", "begin", "rollback", "begin", "commit"]


def test_serialization_failure_at_commit_is_retried() -> None:
    pool = ScriptedPool(commit_blowups=[psycopg.errors.SerializationFailure("commit refused"), None])
    gateway, _recorder = build_gateway(pool)
    settled = gateway.run(failing_then_passing([]), replay_safe=False)
    assert settled.attempts == 2
    assert pool.journal == ["begin", "commit-failed", "begin", "commit"]


def test_retry_budget_exhaustion_surfaces_as_abandoned() -> None:
    pool = ScriptedPool()
    gateway, recorder = build_gateway(pool, budget=4)
    endless = [psycopg.errors.SerializationFailure("again") for _ in range(10)]
    with pytest.raises(TransactionAbandoned) as captured:
        gateway.run(failing_then_passing(endless), replay_safe=True)
    assert "4 attempts" in captured.value.message
    assert captured.value.extra_headers == {"Retry-After": "1"}
    assert len(recorder.naps) == 3
    assert pool.checkouts == 4


def test_constraint_violation_is_not_retried() -> None:
    pool = ScriptedPool()
    gateway, recorder = build_gateway(pool)
    with pytest.raises(psycopg.errors.CheckViolation):
        gateway.run(
            failing_then_passing([psycopg.errors.CheckViolation("balance below zero")]),
            replay_safe=True,
        )
    assert pool.checkouts == 1
    assert recorder.naps == []
    assert pool.journal == ["begin", "rollback"]


def test_business_rejection_rolls_back_without_retry() -> None:
    pool = ScriptedPool()
    gateway, _recorder = build_gateway(pool)
    with pytest.raises(FundsShortfall):
        gateway.run(failing_then_passing([FundsShortfall("not enough")]), replay_safe=True)
    assert pool.journal == ["begin", "rollback"]


def test_connection_loss_before_commit_is_always_retried() -> None:
    pool = ScriptedPool()
    gateway, _recorder = build_gateway(pool)
    settled = gateway.run(
        failing_then_passing([psycopg.OperationalError("server closed the connection unexpectedly")]),
        replay_safe=False,
    )
    assert settled.attempts == 2


def test_connection_loss_during_commit_is_not_replayed_for_unsafe_work() -> None:
    pool = ScriptedPool(commit_blowups=[psycopg.OperationalError("connection lost during COMMIT")])
    gateway, _recorder = build_gateway(pool)
    with pytest.raises(psycopg.OperationalError):
        gateway.run(failing_then_passing([]), replay_safe=False)
    assert pool.checkouts == 1


def test_connection_loss_during_commit_is_replayed_for_idempotent_work() -> None:
    pool = ScriptedPool(commit_blowups=[psycopg.OperationalError("connection lost during COMMIT"), None])
    gateway, _recorder = build_gateway(pool)
    settled = gateway.run(failing_then_passing([]), replay_safe=True)
    assert settled.attempts == 2


def test_ambiguous_commit_code_respects_replay_safety() -> None:
    ambiguous = psycopg.errors.StatementCompletionUnknown("result is ambiguous")
    unsafe_pool = ScriptedPool(commit_blowups=[ambiguous])
    unsafe_gateway, _ = build_gateway(unsafe_pool)
    with pytest.raises(psycopg.errors.StatementCompletionUnknown):
        unsafe_gateway.run(failing_then_passing([]), replay_safe=False)

    safe_pool = ScriptedPool(commit_blowups=[psycopg.errors.StatementCompletionUnknown("again"), None])
    safe_gateway, _ = build_gateway(safe_pool)
    assert safe_gateway.run(failing_then_passing([]), replay_safe=True).attempts == 2


def test_unique_collision_retried_only_when_declared_transient() -> None:
    collision = psycopg.errors.UniqueViolation("duplicate key value")
    declared_pool = ScriptedPool()
    declared_gateway, _ = build_gateway(declared_pool)
    settled = declared_gateway.run(
        failing_then_passing([collision]),
        replay_safe=True,
        transient_codes=frozenset({UNIQUE_COLLISION}),
    )
    assert settled.attempts == 2

    strict_pool = ScriptedPool()
    strict_gateway, _ = build_gateway(strict_pool)
    with pytest.raises(psycopg.errors.UniqueViolation):
        strict_gateway.run(
            failing_then_passing([psycopg.errors.UniqueViolation("duplicate key value")]),
            replay_safe=True,
        )


def test_pool_starvation_maps_to_store_unreachable() -> None:
    pool = ScriptedPool(checkout_blowup=PoolTimeout("couldn't get a connection after 10 sec"))
    gateway, _recorder = build_gateway(pool)
    with pytest.raises(StoreUnreachable):
        gateway.run(failing_then_passing([]), replay_safe=True)


def test_backoff_grows_exponentially_and_respects_cap() -> None:
    plan = BackoffPlan(attempt_budget=10, seed_seconds=0.1, cap_seconds=0.5)
    for failed_attempt, ceiling in [(1, 0.1), (2, 0.2), (3, 0.4), (4, 0.5), (9, 0.5)]:
        samples = [plan.pause_after(failed_attempt) for _ in range(200)]
        assert all(0 <= sample <= ceiling for sample in samples)
        assert max(samples) > ceiling / 2
