from psycopg.crdb import CrdbConnection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from .settings import RuntimeKnobs
import time
from contextlib import contextmanager
from typing import List, Optional
import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout


def build_pool(knobs: RuntimeKnobs) -> ConnectionPool:
    return ConnectionPool(
        conninfo=knobs.database_url,
        connection_class=CrdbConnection,
        min_size=knobs.pool_floor,
        max_size=knobs.pool_ceiling,
        timeout=knobs.pool_wait_seconds,
        name=knobs.application_label,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "application_name": knobs.application_label,
        },
        open=False,
    )


def _iter_conninfo_candidates(knobs: RuntimeKnobs) -> List[str]:
    """
    Supports a list of failover endpoints if present on knobs (e.g., database_urls or fallback_urls),
    otherwise falls back to the primary knobs.database_url.
    """
    candidates: List[str] = []
    for attr in ("database_urls", "fallback_urls", "conninfo_candidates"):
        val = getattr(knobs, attr, None)
        if isinstance(val, (list, tuple)):
            candidates.extend([str(x).strip() for x in val if str(x).strip()])
        elif isinstance(val, str) and val.strip():
            candidates.extend([x.strip() for x in val.split(",") if x.strip()])

    primary = getattr(knobs, "database_url", None)
    if primary and str(primary).strip():
        p = str(primary).strip()
        if p not in candidates:
            candidates.insert(0, p)

    return candidates


class ResilientPoolManager:
    """Manages the ConnectionPool with:
    - Pooling: Opening/closing and borrowing/returning connections safely.
    - Reconnect: Health-checking connections, replacing broken ones, and retrying on connection errors.
    - Failover: Switching to the next candidate endpoint if opening the pool or connecting fails.
    """

    def __init__(
        self,
        knobs: RuntimeKnobs,
        reconnect_attempts: int = 3,
        reconnect_delay: float = 0.2,
    ) -> None:
        self.knobs = knobs
        self.candidates = _iter_conninfo_candidates(knobs)
        self.reconnect_attempts = reconnect_attempts
        self.reconnect_delay = reconnect_delay
        self._active_index: int = 0
        self._pool: Optional[ConnectionPool] = None

    def _clone_knobs_with_url(self, url: str) -> RuntimeKnobs:
        # Clone knobs if possible, or update database_url in place as a fallback
        try:
            return type(self.knobs)(
                **{**vars(self.knobs), "database_url": url}
            )
        except Exception:
            self.knobs.database_url = url
            return self.knobs

    def open_pool(self, force_reopen: bool = False) -> ConnectionPool:
        """Open the primary pool or fail over to an alternative endpoint."""
        if self._pool is not None and not getattr(self._pool, "closed", False) and not force_reopen:
            return self._pool

        if self._pool is not None:
            try:
                self._pool.close()
            except Exception:
                pass
            self._pool = None

        last_exc: Optional[Exception] = None
        total = max(1, len(self.candidates))

        for offset in range(total):
            idx = (self._active_index + offset) % total
            url = self.candidates[idx]
            active_knobs = self._clone_knobs_with_url(url)
            pool = build_pool(active_knobs)
            try:
                pool.open()
                pool.wait()
                self._pool = pool
                self._active_index = idx
                return self._pool
            except Exception as exc:
                last_exc = exc
                try:
                    pool.close()
                except Exception:
                    pass

        raise psycopg.OperationalError(
            f"All database endpoints failed during pool open/failover: {last_exc}"
        )

    def close_pool(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
            finally:
                self._pool = None

    def _is_conn_alive(self, conn) -> bool:
        if conn is None or getattr(conn, "closed", True) or getattr(conn, "broken", False):
            return False
        try:
            conn.execute("SELECT 1")
            return True
        except Exception:
            return False

    def _failover_to_next_endpoint(self) -> None:
        if len(self.candidates) > 1:
            self._active_index = (self._active_index + 1) % len(self.candidates)
            self.open_pool(force_reopen=True)

    @contextmanager
    def connection(self):
        """
        Borrow a healthy connection from the pool with automatic reconnect on broken connections
        and failover to the next node/endpoint when connection failures occur.
        """
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.reconnect_attempts + 1):
            pool = self.open_pool(force_reopen=(attempt > 1 and len(self.candidates) > 1))
            conn = None
            discard_conn = False

            try:
                with pool.connection() as pooled_conn:
                    conn = pooled_conn
                    if not self._is_conn_alive(conn):
                        discard_conn = True
                        if hasattr(conn, "broken"):
                            conn.broken = True
                        raise psycopg.OperationalError("Stale or broken pooled connection")

                    yield conn
                    return

            except (psycopg.OperationalError, psycopg.InterfaceError, PoolTimeout) as exc:
                last_exc = exc
                discard_conn = True
                if conn is not None and hasattr(conn, "broken"):
                    try:
                        conn.broken = True
                    except Exception:
                        pass

                # Attempt failover to the next endpoint before retrying
                if attempt < self.reconnect_attempts:
                    try:
                        self._failover_to_next_endpoint()
                    except Exception:
                        pass
                    time.sleep(self.reconnect_delay * attempt)

            except Exception:
                # Query or application errors should not trigger reconnect or failover
                raise

            finally:
                if discard_conn and conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        raise psycopg.OperationalError(
            f"Database connection failed after {self.reconnect_attempts} attempts: {last_exc}"
        )