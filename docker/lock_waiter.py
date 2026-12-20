"""Wait on the disposable lock with a bounded server-side statement timeout."""

import os
import time
from pathlib import Path

import psycopg


state = Path("/state")
wait_timeout_seconds = int(os.getenv("PRISM_LOCK_WAIT_TIMEOUT_SECONDS", "90"))

for _ in range(wait_timeout_seconds):
    if (state / "lock-holder-acquired").exists():
        break
    time.sleep(1)
else:
    raise SystemExit("Lock holder did not acquire the intended row lock")

with psycopg.connect(
    os.environ["PRISM_DB_DSN"],
    autocommit=False,
    application_name="prism-lock-waiter",
) as connection:
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SET statement_timeout = '{wait_timeout_seconds}s';")
            (state / "lock-waiter-attempting").write_text("ready", encoding="utf-8")
            # The controller verifies pg_stat_activity before assigning any
            # label. This statement is bounded even if validation fails.
            cursor.execute("UPDATE experiment_lock SET marker = marker WHERE id = 1;")
    finally:
        connection.rollback()
        (state / "lock-waiter-attempting").unlink(missing_ok=True)
