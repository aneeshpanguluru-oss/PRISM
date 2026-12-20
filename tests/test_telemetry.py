import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from backend.engine.investigator import Investigator
from backend.models.schema import DiagnosticResult
from backend.telemetry.features import FeatureExtractor
from backend.telemetry.persistence import SQLiteObservationStore
from backend.telemetry.schemas import (
    FEATURE_FIELD_NAMES,
    FEATURE_SCHEMA_VERSION,
    TelemetryObservation,
)


class FeatureExtractorTests(unittest.TestCase):
    def setUp(self):
        self.extractor = FeatureExtractor()

    def test_extracts_reusable_metrics_without_target_data(self):
        evidence = [
            DiagnosticResult(
                diagnostic="dns",
                target="private.example.internal",
                success=True,
                metrics={
                    "ip_addresses": ["203.0.113.10", "2001:db8::10"],
                    "resolution_time_ms": 12.5,
                },
            ),
            DiagnosticResult(
                diagnostic="ping",
                target="private.example.internal",
                success=True,
                metrics={
                    "packet_loss_percent": 0.0,
                    "average_latency_ms": 38.0,
                },
            ),
            DiagnosticResult(
                diagnostic="http",
                target="https://private.example.internal/api",
                success=True,
                metrics={
                    "status_code": 200,
                    "response_time_ms": 42.0,
                    "final_url": "https://private.example.internal/api",
                },
            ),
            DiagnosticResult(
                diagnostic="database",
                target="postgresql://secret@database/prism",
                success=False,
                metrics={
                    "lock_contention": True,
                    "waiting_transactions": 4,
                    "waiting_sessions": 3,
                    "active_sessions": 8,
                    "lock_wait_ms": 650.0,
                },
                error="password=not-for-storage",
            ),
        ]

        features = self.extractor.extract(evidence)
        serialized = features.model_dump_json()

        self.assertEqual(features.feature_schema_version, FEATURE_SCHEMA_VERSION)
        self.assertEqual(features.diagnostic_count, 4)
        self.assertEqual(features.dns_address_count, 2)
        self.assertEqual(features.ping_average_latency_ms, 38.0)
        self.assertEqual(features.http_status_code, 200)
        self.assertFalse(features.http_redirected)
        self.assertTrue(features.database_lock_contention)
        self.assertNotIn("private.example.internal", serialized)
        self.assertNotIn("secret", serialized)
        self.assertNotIn("not-for-storage", serialized)

    def test_marks_unavailable_measurements_as_missing(self):
        features = self.extractor.extract([])

        self.assertEqual(features.diagnostic_count, 0)
        self.assertFalse(features.dns_observed)
        self.assertIsNone(features.dns_resolution_time_ms)
        self.assertTrue(features.dns_resolution_time_ms_missing)
        self.assertIsNone(features.ping_average_latency_ms)
        self.assertTrue(features.ping_average_latency_ms_missing)
        self.assertIsNone(features.http_status_code)
        self.assertTrue(features.http_status_code_missing)

    def test_null_numeric_measurement_is_marked_missing(self):
        features = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="ping",
                target="example.test",
                success=False,
                metrics={
                    "packet_loss_percent": None,
                    "average_latency_ms": None,
                },
            )
        ])

        self.assertIsNone(features.ping_packet_loss_percent)
        self.assertTrue(features.ping_packet_loss_percent_missing)
        self.assertTrue(features.ping_average_latency_ms_missing)

    def test_dns_address_count_missingness_distinguishes_null_and_empty(self):
        unavailable = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="dns", target="example.test", success=False,
                metrics={"ip_addresses": None},
            )
        ])
        empty = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="dns", target="example.test", success=False,
                metrics={"ip_addresses": []},
            )
        ])
        available = FeatureExtractor().extract([
            DiagnosticResult(
                diagnostic="dns", target="example.test", success=True,
                metrics={"ip_addresses": ["192.0.2.10"]},
            )
        ])
        self.assertIsNone(unavailable.dns_address_count)
        self.assertTrue(unavailable.dns_address_count_missing)
        self.assertEqual(empty.dns_address_count, 0)
        self.assertFalse(empty.dns_address_count_missing)
        self.assertEqual(available.dns_address_count, 1)
        self.assertFalse(available.dns_address_count_missing)

    def test_feature_schema_is_fixed_for_partial_evidence(self):
        partial = self.extractor.extract([
            DiagnosticResult(
                diagnostic="ping",
                target="ignored.example",
                success=False,
                metrics={
                    "packet_loss_percent": 100.0,
                    "average_latency_ms": None,
                },
            )
        ])

        self.assertEqual(tuple(partial.model_dump().keys()), FEATURE_FIELD_NAMES)
        self.assertTrue(partial.ping_observed)
        self.assertTrue(partial.ping_average_latency_ms_missing)


class SQLiteObservationStoreTests(unittest.TestCase):
    def test_persists_an_anonymized_observation(self):
        features = FeatureExtractor().extract([])
        observation = TelemetryObservation(
            observation_id="observation-1",
            investigation_id="investigation-1",
            observed_at=datetime.now(timezone.utc),
            investigation_source="real",
            engine_predicted_diagnosis="network_latency",
            verified_incident_label="verified_network_path_latency",
            label_source="incident_review",
            features=features,
        )

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"
            store = SQLiteObservationStore(database_path)
            store.persist(observation)
            saved = store.list_observations()

            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["investigation_id"], "investigation-1")
            self.assertEqual(
                saved[0]["feature_schema_version"],
                FEATURE_SCHEMA_VERSION,
            )
            self.assertEqual(
                saved[0]["engine_predicted_diagnosis"],
                "network_latency",
            )
            self.assertEqual(
                saved[0]["verified_incident_label"],
                "verified_network_path_latency",
            )
            self.assertEqual(saved[0]["features"], features.model_dump())

    def test_investigator_persists_only_when_explicitly_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"

            with patch.dict("os.environ", {}, clear=True):
                Investigator().run_simulated_investigation(
                    target="private.example.internal",
                    failure="network_failure",
                )

            self.assertFalse(database_path.exists())

            with patch.dict(
                "os.environ",
                {
                    "PRISM_TELEMETRY_ENABLED": "true",
                    "PRISM_TELEMETRY_DB_PATH": str(database_path),
                },
                clear=True,
            ):
                Investigator().run_simulated_investigation(
                    target="private.example.internal",
                    failure="network_failure",
                )

            saved = SQLiteObservationStore(database_path).list_observations()
            self.assertEqual(len(saved), 1)
            self.assertEqual(
                saved[0]["engine_predicted_diagnosis"],
                "network_connectivity",
            )
            self.assertIsNone(saved[0]["verified_incident_label"])
            self.assertNotIn("private.example.internal", str(saved[0]))


if __name__ == "__main__":
    unittest.main()
