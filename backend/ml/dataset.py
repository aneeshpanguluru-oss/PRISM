"""Reproducible, privacy-preserving export of verified telemetry for ML."""

import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.telemetry.labels import LABEL_MAPPING_VERSION, canonicalize_label
from backend.telemetry.schemas import FEATURE_SCHEMA_VERSION

LEAKAGE_FIELDS = frozenset({"observation_id", "investigation_id", "observed_at", "collection_session_id", "experiment_id", "round_index", "collector_profile", "collector_configuration_fingerprint", "label_source", "engine_predicted_diagnosis", "experiment_validation_method", "experiment_validated_at"})

@dataclass(frozen=True)
class DatasetRecord:
    features: dict[str, Any]
    canonical_label: str
    group_id: str
    source_observation_id: str

@dataclass
class DatasetBuild:
    records: list[DatasetRecord] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)
    corrections: list[dict[str, str]] = field(default_factory=list)

class VerifiedDatasetBuilder:
    """Build rows from independently verified observations only."""
    def build(self, observations: list[dict]) -> DatasetBuild:
        result = DatasetBuild(); seen_ids: set[str] = set()
        for observation in observations:
            observation_id = str(observation.get("observation_id", ""))
            if observation_id in seen_ids:
                result.excluded.append({"observation_id": observation_id, "reason": "duplicate_observation_id"}); continue
            seen_ids.add(observation_id)
            reason = self._exclusion_reason(observation)
            if reason:
                result.excluded.append({"observation_id": observation_id, "reason": reason}); continue
            normalized = canonicalize_label(observation["verified_incident_label"], collector_profile=observation.get("collector_profile"))
            if normalized is None:
                result.excluded.append({"observation_id": observation_id, "reason": "unsupported_canonical_label"}); continue
            features, corrections = self._correct_features(dict(observation["features"]), observation_id)
            result.corrections.extend(corrections)
            if normalized.reason:
                result.corrections.append({"observation_id": observation_id, "field": "canonical_label", "reason": normalized.reason})
            result.records.append(DatasetRecord(features, normalized.value, str(observation.get("collection_session_id") or observation_id), observation_id))
        return result

    @staticmethod
    def _exclusion_reason(observation: dict) -> str | None:
        if observation.get("investigation_source") not in {"controlled_experiment", "real", "simulated"}: return "unsupported_investigation_source"
        if not observation.get("verified_incident_label") or observation.get("label_source") == "unverified": return "unverified_label"
        if observation.get("feature_schema_version") != FEATURE_SCHEMA_VERSION: return "incompatible_feature_schema"
        if observation.get("features", {}).get("feature_schema_version") != FEATURE_SCHEMA_VERSION: return "incompatible_embedded_feature_schema"
        return None

    @staticmethod
    def _correct_features(features: dict[str, Any], observation_id: str):
        corrections = []
        for field, value in tuple(features.items()):
            if not field.endswith("_missing") and value is None and features.get(f"{field}_missing") is False:
                features[f"{field}_missing"] = True
                corrections.append({"observation_id": observation_id, "field": f"{field}_missing", "reason": "null_feature_value_requires_missingness_flag"})
        features.pop("feature_schema_version", None)
        return features, corrections

class DatasetExporter:
    """Write deterministic feature/label data and an auditable manifest."""
    def export(self, build: DatasetBuild, destination: str | Path) -> dict[str, Path]:
        destination = Path(destination); destination.mkdir(parents=True, exist_ok=True)
        records_path, groups_path = destination / "ml_dataset.jsonl", destination / "ml_groups.jsonl"
        csv_path, manifest_path = destination / "ml_dataset.csv", destination / "ml_dataset_manifest.json"
        ordered_records = sorted(
            build.records,
            key=lambda record: (record.canonical_label, record.source_observation_id),
        )
        dataset_lines = [
            json.dumps(
                {"features": record.features, "canonical_label": record.canonical_label},
                sort_keys=True,
                separators=(",", ":"),
            )
            for record in ordered_records
        ]
        dataset_content = "\n".join(dataset_lines) + ("\n" if dataset_lines else "")
        dataset_content_sha256 = hashlib.sha256(
            dataset_content.encode("utf-8")
        ).hexdigest()
        with records_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(dataset_content)
        with groups_path.open("w", encoding="utf-8") as handle:
            for record in ordered_records:
                handle.write(json.dumps({"group_id": record.group_id, "source_observation_id": record.source_observation_id}, sort_keys=True, separators=(",", ":")) + "\n")
        names = sorted({key for record in ordered_records for key in record.features})
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=[*names, "canonical_label"]); writer.writeheader()
            for record in ordered_records: writer.writerow({**record.features, "canonical_label": record.canonical_label})
        counts: dict[str, int] = {}
        for record in ordered_records: counts[record.canonical_label] = counts.get(record.canonical_label, 0) + 1
        manifest_path.write_text(json.dumps({"dataset_format_version": "1.0.0", "created_at": datetime.now(timezone.utc).isoformat(), "dataset_content_sha256": dataset_content_sha256, "feature_schema_version": FEATURE_SCHEMA_VERSION, "label_mapping_version": LABEL_MAPPING_VERSION, "record_count": len(ordered_records), "class_distribution": counts, "excluded": sorted(build.excluded, key=lambda item: (item["observation_id"], item["reason"])), "corrections": sorted(build.corrections, key=lambda item: (item["observation_id"], item["field"])), "predictor_exclusions": sorted(LEAKAGE_FIELDS), "group_file": groups_path.name}, indent=2, sort_keys=True), encoding="utf-8")
        return {"dataset": records_path, "groups": groups_path, "csv": csv_path, "manifest": manifest_path}
