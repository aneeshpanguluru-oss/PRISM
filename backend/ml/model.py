"""Optional ML support with grouped evaluation and trusted-local artifacts.

Pickle can execute code while loading. PRISM only loads artifacts inside a
configured trusted local directory; never trust a downloaded artifact.
"""
import hashlib
import json
import os
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.ml.dataset import DatasetRecord
from backend.telemetry.labels import CANONICAL_LABELS
from backend.telemetry.schemas import FEATURE_SCHEMA_VERSION

DEFAULT_CONFIDENCE_THRESHOLD = 0.70
MIN_RECORDS_PER_CLASS_FOR_EVALUATION = 2
ARTIFACT_FORMAT_VERSION = "1.0.0"


@dataclass(frozen=True)
class TrainingResult:
    trained: bool
    reason: str | None
    class_distribution: dict[str, int]
    group_count: int
    metrics: dict[str, Any] | None = None


class ModelTrainer:
    """Train only where a disjoint stratified grouped evaluation is possible."""
    def train(self, records: list[DatasetRecord], model_name="logistic_regression"):
        distribution = self._distribution(records)
        groups = {record.group_id for record in records}
        if any(distribution.get(label, 0) < MIN_RECORDS_PER_CLASS_FOR_EVALUATION for label in CANONICAL_LABELS) or len(groups) < 2:
            return TrainingResult(False, "Insufficient independently verified grouped data; each canonical class requires at least two observations from distinct sessions.", distribution, len(groups))
        from sklearn.dummy import DummyClassifier
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.feature_extraction import DictVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import balanced_accuracy_score, classification_report, confusion_matrix, f1_score
        from sklearn.model_selection import StratifiedGroupKFold
        from sklearn.pipeline import Pipeline
        names = sorted({key for record in records for key in record.features})
        X = [self._prepare_features(record.features, names) for record in records]
        y = [record.canonical_label for record in records]
        group_values = [record.group_id for record in records]
        splits = list(StratifiedGroupKFold(n_splits=2, shuffle=True, random_state=42).split(X, y, group_values))
        if not self._valid_group_splits(splits, y, group_values, set(distribution)):
            return TrainingResult(False, "Reliable stratified group evaluation is impossible; a fold lacks class representation or overlaps a collection session.", distribution, len(groups))
        choices = {"dummy": DummyClassifier(strategy="prior"), "logistic_regression": LogisticRegression(max_iter=1000, class_weight="balanced", random_state=42), "random_forest": RandomForestClassifier(n_estimators=50, class_weight="balanced", random_state=42)}
        if model_name not in choices: raise ValueError(f"Unsupported model: {model_name}")
        train, test = splits[0]
        pipeline = Pipeline([("features", DictVectorizer(sparse=True)), ("classifier", choices[model_name])])
        pipeline.fit([X[index] for index in train], [y[index] for index in train])
        predicted = pipeline.predict([X[index] for index in test]); labels = sorted(set(y))
        self.pipeline, self.feature_names = pipeline, names
        return TrainingResult(True, None, distribution, len(groups), {"balanced_accuracy": balanced_accuracy_score([y[i] for i in test], predicted), "macro_f1": f1_score([y[i] for i in test], predicted, average="macro", zero_division=0), "confusion_matrix": confusion_matrix([y[i] for i in test], predicted, labels=labels).tolist(), "labels": labels, "per_class": classification_report([y[i] for i in test], predicted, labels=labels, output_dict=True, zero_division=0), "evaluation": "stratified_group_kfold"})
    def save(self, destination):
        if not hasattr(self, "pipeline"): raise ValueError("No trained model is available to save")
        destination = Path(destination); destination.parent.mkdir(parents=True, exist_ok=True)
        payload = pickle.dumps({"pipeline": self.pipeline})
        destination.write_bytes(payload)
        destination.with_suffix(destination.suffix + ".json").write_text(json.dumps({"artifact_format_version": ARTIFACT_FORMAT_VERSION, "feature_schema_version": FEATURE_SCHEMA_VERSION, "feature_names": self.feature_names, "payload_sha256": hashlib.sha256(payload).hexdigest()}, sort_keys=True), encoding="utf-8")
        return destination
    @staticmethod
    def _distribution(records):
        counts = {}
        for record in records: counts[record.canonical_label] = counts.get(record.canonical_label, 0) + 1
        return counts
    @staticmethod
    def _prepare_features(features, names):
        """DictVectorizer one-hot encodes categoricals; missingness stays explicit."""
        return {
            name: "__missing__" if features.get(name) is None else features.get(name)
            for name in names
        }
    @staticmethod
    def _valid_group_splits(splits, labels, groups, expected):
        for train, test in splits:
            if {groups[i] for i in train} & {groups[i] for i in test}: return False
            if {labels[i] for i in train} != expected or {labels[i] for i in test} != expected: return False
        return True


class MLPredictor:
    """Fail-open predictor for approved artifacts only; threshold is provisional."""
    def __init__(self, artifact, confidence_threshold=DEFAULT_CONFIDENCE_THRESHOLD):
        if artifact.get("feature_schema_version") != FEATURE_SCHEMA_VERSION: raise ValueError("ML artifact feature schema is incompatible")
        self.pipeline, self.feature_names, self.confidence_threshold = artifact["pipeline"], artifact["feature_names"], confidence_threshold
    @classmethod
    def from_environment(cls):
        path, root = os.getenv("PRISM_ML_MODEL_PATH"), os.getenv("PRISM_ML_TRUSTED_MODEL_DIR")
        if not path or not root: return None
        try: return cls.load_trusted(path, root)
        except (OSError, ValueError, pickle.PickleError, ImportError, json.JSONDecodeError): return None
    @classmethod
    def load_trusted(cls, artifact_path, trusted_root):
        artifact_path, trusted_root = Path(artifact_path).resolve(), Path(trusted_root).resolve()
        if trusted_root not in artifact_path.parents: raise ValueError("Model artifact is outside the configured trusted directory")
        metadata = json.loads(artifact_path.with_suffix(artifact_path.suffix + ".json").read_text(encoding="utf-8"))
        if metadata.get("artifact_format_version") != ARTIFACT_FORMAT_VERSION or metadata.get("feature_schema_version") != FEATURE_SCHEMA_VERSION: raise ValueError("ML artifact metadata is incompatible")
        payload = artifact_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != metadata.get("payload_sha256"): raise ValueError("ML artifact checksum does not match metadata")
        # Checksum verification does not make pickle safe; directory trust is required.
        raw = pickle.loads(payload)
        return cls({"pipeline": raw["pipeline"], "feature_names": metadata["feature_names"], "feature_schema_version": metadata["feature_schema_version"]})
    def predict(self, features):
        row = ModelTrainer._prepare_features(features, self.feature_names)
        probabilities = self.pipeline.predict_proba([row])[0]; classes = self.pipeline.named_steps["classifier"].classes_
        ranked = sorted(({"label": str(label), "probability": round(float(probability), 6)} for label, probability in zip(classes, probabilities)), key=lambda item: item["probability"], reverse=True)
        return {"available": True, "abstained": ranked[0]["probability"] < self.confidence_threshold, "confidence_threshold": self.confidence_threshold, "ranked_probabilities": ranked}
