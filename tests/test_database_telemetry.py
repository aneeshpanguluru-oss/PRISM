import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from backend.diagnostics.database import (
    check_database,
    classify_database_connection_failure,
)
from backend.models.schema import DiagnosticResult
from backend.telemetry.features import FeatureExtractor
from backend.telemetry.persistence import SQLiteObservationStore
from backend.telemetry.schemas import FEATURE_SCHEMA_VERSION, TelemetryObservation


class FakeCursor:
    def __init__(self, results):
        self.results = iter(results)
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query):
        self.executed.append(query)

    def fetchone(self):
        return next(self.results)


class FakeConnection:
    def __init__(self, cursor):
        self.cursor_instance = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def cursor(self):
        return self.cursor_instance


class DatabaseCollectorTelemetryTests(unittest.TestCase):
    def test_success_records_connection_and_query_timings(self):
        cursor = FakeCursor([(1,), (0, 2), (None,)])
        connection = FakeConnection(cursor)

        with (
            patch("backend.diagnostics.database.psycopg.connect", return_value=connection),
            patch(
                "backend.diagnostics.database.time.perf_counter",
                side_effect=[10.0, 10.012, 11.0, 11.025],
            ),
        ):
            result = check_database("db://local-test")

        self.assertTrue(result.success)
        self.assertTrue(result.metrics["database_connection_success"])
        self.assertEqual(result.metrics["database_connection_time_ms"], 12.0)
        self.assertEqual(result.metrics["database_query_response_time_ms"], 25.0)
        self.assertFalse(result.metrics["lock_contention"])
        self.assertEqual(len(cursor.executed), 3)
        self.assertEqual(cursor.executed[0], "SELECT 1;")

    def test_lock_contention_preserves_existing_metrics_and_new_timings(self):
        cursor = FakeCursor([(1,), (3, 7), (850.0,)])
        connection = FakeConnection(cursor)

        with patch("backend.diagnostics.database.psycopg.connect", return_value=connection):
            result = check_database("db://local-test")

        self.assertFalse(result.success)
        self.assertTrue(result.metrics["database_connection_success"])
        self.assertTrue(result.metrics["lock_contention"])
        self.assertEqual(result.metrics["waiting_sessions"], 3)
        self.assertEqual(result.metrics["active_sessions"], 7)
        self.assertEqual(result.metrics["lock_wait_ms"], 850.0)
        self.assertIn("database_query_response_time_ms", result.metrics)

    def test_query_failure_is_generic_and_keeps_successful_connection_metrics(self):
        class QueryFailureCursor(FakeCursor):
            def execute(self, query):
                raise RuntimeError("postgresql://user:password@private-host/db")

        connection = FakeConnection(QueryFailureCursor([]))
        with patch("backend.diagnostics.database.psycopg.connect", return_value=connection):
            result = check_database("db://local-test")

        self.assertFalse(result.success)
        self.assertTrue(result.metrics["database_connection_success"])
        self.assertNotIn("database_query_response_time_ms", result.metrics)
        self.assertEqual(result.error, "PostgreSQL database diagnostic failed")
        self.assertNotIn("password", result.error.lower())

    def test_connection_failure_categories_are_bounded(self):
        cases = {
            "operation timed out": "timeout",
            "password authentication failed": "authentication_failed",
            "connection refused": "refused",
            "could not connect to server": "unavailable",
            "unexpected issue": "unknown",
        }

        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(
                    classify_database_connection_failure(RuntimeError(message)),
                    expected,
                )

    def test_connection_failure_does_not_leak_dsn_or_exception_text(self):
        with patch(
            "backend.diagnostics.database.psycopg.connect",
            side_effect=RuntimeError(
                "password authentication failed for postgresql://admin:secret@private-host/db"
            ),
        ):
            result = check_database("db://local-test")

        self.assertFalse(result.success)
        self.assertFalse(result.metrics["database_connection_success"])
        self.assertEqual(
            result.metrics["database_connection_failure_category"],
            "authentication_failed",
        )
        self.assertNotIn("secret", str(result.metrics))
        self.assertNotIn("private-host", str(result.metrics))
        self.assertEqual(result.error, "PostgreSQL connection failed")


class DatabaseFeatureTelemetryTests(unittest.TestCase):
    def test_new_database_metrics_are_extracted_with_missingness(self):
        features = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="database",
                target="postgresql://user:secret@private-host/database",
                success=True,
                metrics={
                    "database_connection_success": True,
                    "database_connection_time_ms": 14.5,
                    "database_query_response_time_ms": 3.2,
                    "lock_contention": False,
                },
                error="private diagnostic error",
            )
        ])

        self.assertEqual(features.feature_schema_version, FEATURE_SCHEMA_VERSION)
        self.assertTrue(features.database_connection_success)
        self.assertFalse(features.database_connection_success_missing)
        self.assertEqual(features.database_connection_time_ms, 14.5)
        self.assertEqual(features.database_query_response_time_ms, 3.2)
        self.assertFalse(features.database_query_response_time_ms_missing)
        self.assertIsNone(features.database_connection_failure_category)
        self.assertTrue(features.database_connection_failure_category_missing)
        self.assertNotIn("secret", features.model_dump_json())
        self.assertNotIn("private-host", features.model_dump_json())

    def test_connection_failure_features_are_explicit_and_query_is_missing(self):
        features = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="database",
                target="db://ignored",
                success=False,
                metrics={
                    "database_connection_success": False,
                    "database_connection_time_ms": 25.0,
                    "database_connection_failure_category": "refused",
                },
            )
        ])

        self.assertFalse(features.database_connection_success)
        self.assertFalse(features.database_connection_success_missing)
        self.assertEqual(features.database_connection_failure_category, "refused")
        self.assertFalse(features.database_connection_failure_category_missing)
        self.assertIsNone(features.database_query_response_time_ms)
        self.assertTrue(features.database_query_response_time_ms_missing)


class DatabaseTelemetryMigrationTests(unittest.TestCase):
    def test_v11_observation_remains_readable_with_a_v13_feature_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"
            connection = sqlite3.connect(database_path)
            try:
                connection.execute(
                    """
                    CREATE TABLE telemetry_observations (
                        observation_id TEXT PRIMARY KEY,
                        investigation_id TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        telemetry_schema_version TEXT NOT NULL,
                        feature_schema_version TEXT NOT NULL,
                        investigation_source TEXT NOT NULL,
                        engine_predicted_diagnosis TEXT,
                        verified_incident_label TEXT,
                        label_source TEXT,
                        collection_session_id TEXT,
                        experiment_id TEXT,
                        round_index INTEGER,
                        collector_profile TEXT,
                        collector_configuration_fingerprint TEXT,
                        features_json TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO telemetry_observations VALUES
                    ('old', 'old-investigation', '2026-01-01T00:00:00+00:00',
                     '1.1.0', '1.0.0', 'real', 'healthy', NULL, 'unverified',
                     NULL, NULL, NULL, NULL, NULL, '{}')
                    """
                )
                connection.commit()
            finally:
                connection.close()

            store = SQLiteObservationStore(database_path)
            features = FeatureExtractor().extract([])
            store.persist(TelemetryObservation(
                observation_id="new",
                investigation_id="new-investigation",
                observed_at=datetime.now(timezone.utc),
                investigation_source="real",
                features=features,
            ))
            saved = store.list_observations()

            self.assertEqual(len(saved), 2)
            self.assertEqual(saved[0]["telemetry_schema_version"], "1.1.0")
            self.assertEqual(saved[0]["feature_schema_version"], "1.0.0")
            self.assertEqual(saved[1]["telemetry_schema_version"], "1.3.0")
            self.assertEqual(saved[1]["feature_schema_version"], "1.1.0")


if __name__ == "__main__":
    unittest.main()
