import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

from backend.collection.runner import (
    CollectionLimits,
    CollectionRunner,
    CollectionSafetyError,
    CollectionTargets,
    CollectorFunctions,
)
from backend.diagnostics.database import check_database
from backend.diagnostics.dns import run_dns_lookup
from backend.diagnostics.http import run_http_check
from backend.diagnostics.ping import run_ping
from backend.models.schema import DiagnosticResult
from backend.telemetry.features import FeatureExtractor
from backend.telemetry.persistence import SQLiteObservationStore
from backend.telemetry.schemas import TelemetryObservation


class ManualClock:
    def __init__(self):
        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self):
        return self.current

    def advance(self, seconds):
        self.current += timedelta(seconds=seconds)


class CollectorStubs:
    def __init__(self):
        self.calls = []
        self.dns_started = threading.Event()
        self.release_dns = threading.Event()
        self.block_dns = False

    def dns(self, host):
        self.calls.append(("dns", host))
        self.dns_started.set()
        if self.block_dns:
            self.release_dns.wait(timeout=2)
        return DiagnosticResult(
            diagnostic="dns",
            target=host,
            success=True,
            metrics={"ip_addresses": ["192.0.2.1"], "resolution_time_ms": 8.0},
        )

    def ping(self, host, count):
        self.calls.append(("ping", host, count))
        return DiagnosticResult(
            diagnostic="ping",
            target=host,
            success=True,
            metrics={"packet_loss_percent": 0.0, "average_latency_ms": 12.0},
        )

    def http(self, url):
        self.calls.append(("http", url))
        return DiagnosticResult(
            diagnostic="http",
            target=url,
            success=True,
            metrics={"status_code": 200, "response_time_ms": 20.0},
        )

    def database(self, target):
        self.calls.append(("database", target))
        return DiagnosticResult(
            diagnostic="database",
            target=target,
            success=True,
            metrics={
                "lock_contention": False,
                "waiting_transactions": 0,
                "waiting_sessions": 0,
                "active_sessions": 1,
                "lock_wait_ms": 0.0,
            },
        )

    def functions(self):
        return CollectorFunctions(
            dns=self.dns,
            ping=self.ping,
            http=self.http,
            database=self.database,
        )


class CollectionRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.database_path = Path(self.temporary_directory.name) / "telemetry.sqlite3"
        self.store = SQLiteObservationStore(self.database_path)
        self.clock = ManualClock()
        self.stubs = CollectorStubs()
        self.runner = CollectionRunner(
            self.store,
            collectors=self.stubs.functions(),
            clock=self.clock.now,
        )
        self.targets = CollectionTargets(
            dns_host="local.test",
            ping_host="local.test",
            http_url="http://local.test/health",
            database_target="db://local-test",
        )

    def run_round(self, round_index=1, profile="baseline"):
        return self.runner.run_round(
            collection_session_id="session-1",
            experiment_id="experiment-1",
            round_index=round_index,
            collector_profile=profile,
            targets=self.targets,
        )

    def test_runner_calls_each_existing_collector_once(self):
        observation = self.run_round()

        self.assertEqual(
            self.stubs.calls,
            [
                ("dns", "local.test"),
                ("ping", "local.test", 4),
                ("http", "http://local.test/health"),
                ("database", "db://local-test"),
            ],
        )
        self.assertEqual(observation.investigation_source, "controlled_experiment")
        self.assertIsNone(observation.engine_predicted_diagnosis)
        self.assertIsNone(observation.verified_incident_label)
        self.assertEqual(observation.label_source, "unverified")
        self.assertEqual(observation.features.diagnostic_count, 4)
        self.assertTrue(observation.collector_configuration_fingerprint)

    def test_default_collection_functions_reference_existing_collectors(self):
        functions = CollectorFunctions()

        self.assertIs(functions.dns, run_dns_lookup)
        self.assertIs(functions.ping, run_ping)
        self.assertIs(functions.http, run_http_check)
        self.assertIs(functions.database, check_database)

    def test_metadata_persistence_excludes_targets_and_sensitive_values(self):
        self.run_round(profile="db_lock_contention")
        saved = self.store.list_observations()

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["telemetry_schema_version"], "1.3.0")
        self.assertEqual(saved[0]["collection_session_id"], "session-1")
        self.assertEqual(saved[0]["experiment_id"], "experiment-1")
        self.assertEqual(saved[0]["round_index"], 1)
        self.assertEqual(saved[0]["collector_profile"], "db_lock_contention")
        self.assertNotIn("local.test", str(saved[0]))
        self.assertNotIn("db://local-test", str(saved[0]))
        self.assertNotIn("192.0.2.1", str(saved[0]))

    def test_duplicate_round_is_rejected(self):
        self.run_round()

        with self.assertRaises(CollectionSafetyError):
            self.run_round()

    def test_minimum_interval_is_enforced(self):
        self.run_round()

        with self.assertRaises(CollectionSafetyError):
            self.run_round(round_index=2)

        self.clock.advance(30)
        self.run_round(round_index=2)

    def test_maximum_session_rounds_are_enforced(self):
        for round_index in range(1, 11):
            if round_index > 1:
                self.clock.advance(30)
            self.run_round(round_index=round_index)

        self.clock.advance(30)
        with self.assertRaises(CollectionSafetyError):
            self.run_round(round_index=11)

    def test_same_target_parallel_collection_is_rejected(self):
        self.stubs.block_dns = True

        worker = threading.Thread(target=self.run_round)
        worker.start()
        self.assertTrue(self.stubs.dns_started.wait(timeout=1))

        with self.assertRaises(CollectionSafetyError):
            self.runner.run_round(
                collection_session_id="session-2",
                experiment_id="experiment-2",
                round_index=1,
                collector_profile="baseline",
                targets=self.targets,
            )

        self.stubs.release_dns.set()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())

    def test_missing_database_values_are_preserved(self):
        targets = CollectionTargets(
            dns_host="local.test",
            ping_host="local.test",
            http_url="http://local.test/health",
        )
        observation = self.runner.run_round(
            collection_session_id="session-no-db",
            experiment_id="experiment-1",
            round_index=1,
            collector_profile="baseline",
            targets=targets,
        )

        self.assertFalse(observation.features.database_observed)
        self.assertTrue(observation.features.database_lock_wait_ms_missing)
        self.assertNotIn("database", [call[0] for call in self.stubs.calls])

    def test_collector_failure_does_not_write_partial_observation(self):
        def failing_http(url):
            raise RuntimeError("collector failure")

        runner = CollectionRunner(
            self.store,
            collectors=CollectorFunctions(
                dns=self.stubs.dns,
                ping=self.stubs.ping,
                http=failing_http,
                database=self.stubs.database,
            ),
            clock=self.clock.now,
        )

        with self.assertRaises(RuntimeError):
            runner.run_round(
                collection_session_id="failure-session",
                experiment_id="experiment-1",
                round_index=1,
                collector_profile="baseline",
                targets=self.targets,
            )

        self.assertEqual(self.store.list_observations(), [])


class SQLiteMigrationTests(unittest.TestCase):
    def test_v1_database_is_migrated_when_a_v13_observation_is_saved(self):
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
                        feature_schema_version TEXT NOT NULL,
                        investigation_source TEXT NOT NULL,
                        engine_predicted_diagnosis TEXT,
                        verified_incident_label TEXT,
                        features_json TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO telemetry_observations VALUES
                    ('old-observation', 'old-investigation', '2026-01-01T00:00:00+00:00',
                     '1.0.0', 'real', 'healthy', NULL, '{}')
                    """
                )
                connection.commit()
            finally:
                connection.close()

            store = SQLiteObservationStore(database_path)
            observation = TelemetryObservation(
                observation_id="new-observation",
                investigation_id="new-investigation",
                observed_at=datetime.now(timezone.utc),
                investigation_source="controlled_experiment",
                collection_session_id="session-1",
                experiment_id="experiment-1",
                round_index=1,
                collector_profile="baseline",
                collector_configuration_fingerprint="fingerprint",
                features=FeatureExtractor().extract([]),
            )
            store.persist(observation)
            saved = store.list_observations()

            self.assertEqual(len(saved), 2)
            self.assertEqual(saved[0]["telemetry_schema_version"], "1.0.0")
            self.assertEqual(saved[1]["telemetry_schema_version"], "1.3.0")
            self.assertEqual(saved[1]["collector_profile"], "baseline")


class LabelProvenanceTests(unittest.TestCase):
    def test_unverified_prediction_cannot_be_a_verified_label(self):
        with self.assertRaises(ValidationError):
            TelemetryObservation(
                observation_id="observation-1",
                investigation_id="investigation-1",
                observed_at=datetime.now(timezone.utc),
                investigation_source="controlled_experiment",
                engine_predicted_diagnosis="network_latency",
                verified_incident_label="network_latency",
                label_source="unverified",
                features=FeatureExtractor().extract([]),
            )

    def test_independent_label_provenance_is_allowed(self):
        observation = TelemetryObservation(
            observation_id="observation-1",
            investigation_id="investigation-1",
            observed_at=datetime.now(timezone.utc),
            investigation_source="controlled_experiment",
            verified_incident_label="verified_http_failure",
            label_source="experiment_manifest",
            features=FeatureExtractor().extract([]),
        )

        self.assertEqual(observation.label_source, "experiment_manifest")


class CollectionLimitsTests(unittest.TestCase):
    def test_safe_limits_cannot_be_weakened(self):
        with self.assertRaises(ValueError):
            CollectionLimits(max_rounds_per_session=11)

        with self.assertRaises(ValueError):
            CollectionLimits(minimum_interval_seconds=0)

        with self.assertRaises(ValueError):
            CollectionLimits(ping_probe_count=1)

        with self.assertRaises(ValueError):
            CollectionLimits(database_query_limit=2)


if __name__ == "__main__":
    unittest.main()
