"""Acquire and release one disposable PostgreSQL row lock with a hard bound."""

import os
import time
from pathlib import Path

import psycopg


state = Path("/state")
state.mkdir(parents=True, exist_ok=True)
hold_timeout_seconds = int(os.getenv("PRISM_LOCK_HOLD_TIMEOUT_SECONDS", "90"))

with psycopg.connect(
    os.environ["PRISM_DB_DSN"],
    autocommit=False,
    application_name="prism-lock-holder",
) as connection:
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SET idle_in_transaction_session_timeout = '{hold_timeout_seconds}s';"
            )
            cursor.execute("UPDATE experiment_lock SET marker = marker WHERE id = 1;")
            # The update completed while the transaction remains open, so the
            # row lock is acquired before the controller can validate it.
            (state / "lock-holder-acquired").write_text("ready", encoding="utf-8")
            time.sleep(hold_timeout_seconds)
    finally:
        connection.rollback()
        (state / "lock-holder-acquired").unlink(missing_ok=True)
