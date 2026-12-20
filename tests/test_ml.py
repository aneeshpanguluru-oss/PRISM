import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.engine.investigator import Investigator
from backend.ml.dataset import DatasetExporter, DatasetRecord, VerifiedDatasetBuilder
from backend.ml.model import MLPredictor, ModelTrainer
from backend.models.schema import InvestigationReport
from backend.telemetry.labels import CANONICAL_LABELS, canonicalize_label


def observation(label, profile, features, *, source="controlled_experiment", label_source="experiment_manifest", observation_id="id", session="session"):
    return {"observation_id": observation_id, "investigation_source": source, "verified_incident_label": label, "label_source": label_source, "collector_profile": profile, "collection_session_id": session, "feature_schema_version": "1.1.0", "features": {"feature_schema_version": "1.1.0", **features}}


def fixture_records():
    """Synthetic test-only fixture; it is never read by dataset export."""
    records = []
    for session in range(2):
        for index, label in enumerate(sorted(CANONICAL_LABELS)):
            records.append(DatasetRecord({"signal": float(index), "category": label, "missing_value": None, "missing_value_missing": True}, label, f"session-{session}", f"fixture-{session}-{label}"))
    return records


class CanonicalLabelTests(unittest.TestCase):
    def test_every_canonical_and_legacy_label(self):
        for label in CANONICAL_LABELS:
            with self.subTest(label=label): self.assertEqual(canonicalize_label(label, collector_profile="baseline").value, label)
        self.assertEqual(canonicalize_label("service_or_http_failure", collector_profile="http_failure").value, "http_failure")
        self.assertEqual(canonicalize_label("network_latency", collector_profile="high_latency").value, "application_latency")
    def test_unknown_missing_and_wrong_context_are_rejected(self):
        self.assertIsNone(canonicalize_label(None, collector_profile="baseline"))
        self.assertIsNone(canonicalize_label("unknown", collector_profile="baseline"))
        self.assertIsNone(canonicalize_label("network_latency", collector_profile="baseline"))


class DatasetTests(unittest.TestCase):
    def test_export_only_correction_preserves_source_and_marks_null_numeric_missing(self):
        source = observation("dns_failure", "dns_failure", {"ping_packet_loss_percent": None, "ping_packet_loss_percent_missing": False}, observation_id="dns")
        build = VerifiedDatasetBuilder().build([source])
        self.assertFalse(source["features"]["ping_packet_loss_percent_missing"])
        self.assertTrue(build.records[0].features["ping_packet_loss_percent_missing"])
    def test_unverified_and_duplicate_observations_are_excluded(self):
        valid = observation("healthy", "baseline", {"dns_success": True}, observation_id="same")
        build = VerifiedDatasetBuilder().build([valid, valid, observation(None, "baseline", {}, observation_id="none", label_source="unverified")])
        self.assertEqual(len(build.records), 1)
        self.assertEqual({item["reason"] for item in build.excluded}, {"duplicate_observation_id", "unverified_label"})
    def test_repeated_exports_have_the_same_content_hash(self):
        build = VerifiedDatasetBuilder().build([observation("healthy", "baseline", {"dns_success": True}, observation_id="safe", session="session-a")])
        with tempfile.TemporaryDirectory() as directory:
            first = DatasetExporter().export(build, Path(directory) / "one")
            second = DatasetExporter().export(build, Path(directory) / "two")
            first_manifest = json.loads(Path(first["manifest"]).read_text())
            second_manifest = json.loads(Path(second["manifest"]).read_text())
            self.assertEqual(first_manifest["dataset_content_sha256"], second_manifest["dataset_content_sha256"])
            self.assertEqual(Path(first["dataset"]).read_bytes(), Path(second["dataset"]).read_bytes())


class ModelTests(unittest.TestCase):
    def test_grouped_fixture_trains_without_session_overlap(self):
        trainer = ModelTrainer(); result = trainer.train(fixture_records(), "logistic_regression")
        self.assertTrue(result.trained)
        self.assertEqual(result.metrics["evaluation"], "stratified_group_kfold")
    def test_supported_classifier_names(self):
        for model_name in ("dummy", "logistic_regression", "random_forest"):
            with self.subTest(model_name=model_name): self.assertTrue(ModelTrainer().train(fixture_records(), model_name).trained)
    def test_serialization_trusted_load_probabilities_and_abstention(self):
        trainer = ModelTrainer(); self.assertTrue(trainer.train(fixture_records()).trained)
        with tempfile.TemporaryDirectory() as directory:
            artifact = trainer.save(Path(directory) / "trusted" / "model.pkl")
            predictor = MLPredictor.load_trusted(artifact, Path(directory) / "trusted")
            result = predictor.predict(fixture_records()[0].features)
            self.assertEqual(result["ranked_probabilities"], sorted(result["ranked_probabilities"], key=lambda item: item["probability"], reverse=True))
            self.assertIn("abstained", result)
            self.assertTrue(MLPredictor({"pipeline": predictor.pipeline, "feature_names": predictor.feature_names, "feature_schema_version": "1.1.0"}, confidence_threshold=1.0).predict(fixture_records()[0].features)["abstained"])
    def test_untrusted_path_and_tampered_artifact_are_rejected(self):
        trainer = ModelTrainer(); trainer.train(fixture_records())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); artifact = trainer.save(root / "trusted" / "model.pkl")
            with self.assertRaises(ValueError): MLPredictor.load_trusted(artifact, root / "other")
            artifact.write_bytes(b"tampered")
            with self.assertRaises(ValueError): MLPredictor.load_trusted(artifact, root / "trusted")
    def test_insufficient_grouped_data_does_not_train(self):
        result = ModelTrainer().train([fixture_records()[0]])
        self.assertFalse(result.trained); self.assertIsNone(result.metrics)
    def test_impossible_stratification_rejects_without_training_or_random_fallback(self):
        # Every class has two rows, so the basic count guard passes. Five
        # classes occur only in one session, making class-complete group folds
        # impossible. This fixture is test-only and never enters telemetry.
        invalid = [
            DatasetRecord({"signal": float(index)}, label, "shared-session", f"shared-{label}-{copy}")
            for index, label in enumerate(sorted(CANONICAL_LABELS))
            for copy in range(2)
        ]
        invalid.append(DatasetRecord({"signal": 99.0}, "healthy", "other-session", "other-healthy"))
        trainer = ModelTrainer(); result = trainer.train(invalid)
        self.assertFalse(result.trained)
        self.assertIn("stratified group", result.reason)
        self.assertIsNone(result.metrics)
        self.assertFalse(hasattr(trainer, "pipeline"))
    def test_model_unavailable_and_prediction_failure_leave_rule_report_unchanged(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(MLPredictor.from_environment())
        investigator = Investigator(); report = InvestigationReport(target="test", tests_executed=[], evidence=[], hypotheses=[], final_diagnosis="healthy")
        investigator.ml_predictor = type("Broken", (), {"predict": lambda *_: (_ for _ in ()).throw(RuntimeError("broken"))})()
        investigator._attach_ml_contribution(report)
        self.assertEqual(report.final_diagnosis, "healthy"); self.assertIsNone(report.ml_contribution)


if __name__ == "__main__": unittest.main()
