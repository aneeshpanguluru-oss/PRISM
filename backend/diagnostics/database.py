import os
import time

import psycopg

from backend.models.schema import DiagnosticResult


DEFAULT_DATABASE_DSN = "dbname=prism user=postgres host=localhost port=5432"


def classify_database_connection_failure(exc: Exception) -> str:
    """Return a bounded, storage-safe category without exposing exception text."""

    description = f"{type(exc).__name__} {exc}".lower()

    if "timeout" in description or "timed out" in description:
        return "timeout"

    if (
        "invalidpassword" in description
        or "authentication failed" in description
        or "password authentication" in description
    ):
        return "authentication_failed"

    if "connection refused" in description or "refused" in description:
        return "refused"

    if any(
        marker in description
        for marker in (
            "could not connect",
            "connection failure",
            "network unreachable",
            "server closed",
            "unavailable",
        )
    ):
        return "unavailable"

    return "unknown"


def check_database(target: str) -> DiagnosticResult:
    """
    Inspect a PostgreSQL database for active lock contention.

    Returns real PostgreSQL evidence that can be consumed by PRISM's
    investigation engine. Configure the connection with PRISM_DB_DSN.
    """

    database_dsn = os.getenv("PRISM_DB_DSN", DEFAULT_DATABASE_DSN)
    connection_started = time.perf_counter()

    try:
        connection = psycopg.connect(database_dsn)
    except Exception as exc:
        connection_time_ms = (time.perf_counter() - connection_started) * 1000

        return DiagnosticResult(
            diagnostic="database",
            target=target,
            success=False,
            metrics={
                "database_connection_success": False,
                "database_connection_time_ms": round(connection_time_ms, 2),
                "database_connection_failure_category": (
                    classify_database_connection_failure(exc)
                ),
            },
            error="PostgreSQL connection failed",
        )

    connection_time_ms = (time.perf_counter() - connection_started) * 1000

    try:
        with connection as conn:

            with conn.cursor() as cur:
                query_started = time.perf_counter()
                cur.execute("SELECT 1;")
                cur.fetchone()
                query_response_time_ms = (
                    time.perf_counter() - query_started
                ) * 1000

                cur.execute(
                    """
                    SELECT
                        count(*) FILTER (
                            WHERE wait_event_type = 'Lock'
                        ) AS waiting_sessions,
                        count(*) FILTER (
                            WHERE state = 'active'
                        ) AS active_sessions
                    FROM pg_stat_activity
                    WHERE datname = current_database();
                    """
                )

                row = cur.fetchone()

                waiting_sessions = row[0] if row else 0
                active_sessions = row[1] if row else 0

                # Find the oldest currently waiting transaction.
                cur.execute(
                    """
                    SELECT
                        EXTRACT(
                            EPOCH FROM (clock_timestamp() - xact_start)
                        ) * 1000
                    FROM pg_stat_activity
                    WHERE datname = current_database()
                      AND wait_event_type = 'Lock'
                      AND xact_start IS NOT NULL
                    ORDER BY xact_start
                    LIMIT 1;
                    """
                )

                wait_row = cur.fetchone()

                lock_wait_ms = (
                    float(wait_row[0])
                    if wait_row and wait_row[0] is not None
                    else 0.0
                )

        lock_contention = waiting_sessions > 0

        if lock_contention:
            return DiagnosticResult(
                diagnostic="database",
                target=target,
                success=False,
                metrics={
                    "database_connection_success": True,
                    "database_connection_time_ms": round(connection_time_ms, 2),
                    "database_query_response_time_ms": round(
                        query_response_time_ms,
                        2,
                    ),
                    "lock_contention": True,
                    "waiting_transactions": waiting_sessions,
                    "waiting_sessions": waiting_sessions,
                    "active_sessions": active_sessions,
                    "lock_wait_ms": round(lock_wait_ms, 2),
                },
                error="PostgreSQL lock contention detected",
            )

        return DiagnosticResult(
            diagnostic="database",
            target=target,
            success=True,
            metrics={
                "database_connection_success": True,
                "database_connection_time_ms": round(connection_time_ms, 2),
                "database_query_response_time_ms": round(
                    query_response_time_ms,
                    2,
                ),
                "lock_contention": False,
                "waiting_transactions": 0,
                "waiting_sessions": 0,
                "active_sessions": active_sessions,
                "lock_wait_ms": 0.0,
            },
        )

    except Exception:
        return DiagnosticResult(
            diagnostic="database",
            target=target,
            success=False,
            metrics={
                "database_connection_success": True,
                "database_connection_time_ms": round(connection_time_ms, 2),
            },
            error="PostgreSQL database diagnostic failed",
        )
