from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import psycopg
from app import database as db


def _make_knobs(with_fallback: bool = True):
    return SimpleNamespace(
        database_url="postgresql://db1:5432/app",
        fallback_urls=["postgresql://db2:5432/app"] if with_fallback else [],
        pool_floor=1,
        pool_ceiling=3,
        pool_wait_seconds=2,
        application_label="test-pool",
    )


def _conn_context(conn):
    cm = MagicMock()
    cm.__enter__.return_value = conn
    cm.__exit__.return_value = None
    return cm


def run_all_tests():
    # 1) Failover to secondary endpoint when first pool fails to open
    bad_pool = MagicMock(closed=False)
    bad_pool.open.side_effect = psycopg.OperationalError("primary endpoint down")

    healthy_conn = MagicMock(closed=False, broken=False)
    healthy_conn.execute.return_value = None

    good_pool = MagicMock(closed=False)
    good_pool.open.return_value = None
    good_pool.wait.return_value = None
    good_pool.connection.return_value = _conn_context(healthy_conn)

    with patch.object(db, "build_pool", side_effect=[bad_pool, good_pool]):
        mgr = db.ResilientPoolManager(_make_knobs(with_fallback=True), reconnect_attempts=2, reconnect_delay=0.01)
        mgr.open_pool()
        assert mgr._active_index == 1
        with mgr.connection() as conn:
            conn.execute("SELECT 1")
        mgr.close_pool()
    print("[PASS] Failover + Pooling")

    # 2) Reconnect when a pooled connection is broken
    broken_conn = MagicMock(closed=False, broken=False)
    broken_conn.execute.side_effect = psycopg.OperationalError("connection reset")

    recovered_conn = MagicMock(closed=False, broken=False)
    recovered_conn.execute.return_value = None

    pool_for_reconnect = MagicMock(closed=False)
    pool_for_reconnect.open.return_value = None
    pool_for_reconnect.wait.return_value = None
    pool_for_reconnect.connection.side_effect = [
        _conn_context(broken_conn),
        _conn_context(recovered_conn),
    ]

    with patch.object(db, "build_pool", return_value=pool_for_reconnect):
        mgr = db.ResilientPoolManager(_make_knobs(with_fallback=False), reconnect_attempts=2, reconnect_delay=0.01)
        with mgr.connection() as conn:
            conn.execute("SELECT 1")
        assert broken_conn.broken is True
        assert broken_conn.close.called
        mgr.close_pool()
    print("[PASS] Reconnect on broken connection")


if __name__ == "__main__":
    run_all_tests()