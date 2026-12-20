"""Experiment manifest lifecycle separated from PRISM diagnosis results."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from backend.collection.runner import CollectionRunner, CollectionTargets
from backend.experiments.schemas import EXPERIMENT_SCENARIOS, VERIFIED_LABELS, ExperimentManifest
from backend.telemetry.schemas import TelemetryObservation


class ExperimentValidationError(ValueError):
    """Raised when collection is requested without independent validation."""


class ExperimentController:
    """Create, validate, and persist manifests for explicitly run experiments."""

    def __init__(
        self,
        manifest_directory: str | Path,
        clock: Callable[[], datetime] | None = None,
    ):
        self.manifest_directory = Path(manifest_directory)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def start(
        self,
        scenario: str,
        fault_configuration: dict[str, str],
        validation_method: str,
    ) -> ExperimentManifest:
        if scenario not in EXPERIMENT_SCENARIOS:
            raise ValueError(f"Unknown experiment scenario: {scenario}")

        manifest = ExperimentManifest(
            experiment_id=str(uuid4()),
            intended_failure_category=scenario,
            fault_configuration=fault_configuration,
            validation_method=validation_method,
            experiment_started_at=self._now(),
        )
        self.save(manifest)

        return manifest

    def validate(
        self,
        manifest: ExperimentManifest,
        independent_validator: Callable[[], bool],
    ) -> ExperimentManifest:
        validation_passed = independent_validator()
        completed = manifest.model_copy(
            update={
                "experiment_ended_at": self._now(),
                "validation_passed": validation_passed,
                "validated_at": self._now() if validation_passed else None,
                "verified_incident_label": (
                    VERIFIED_LABELS[manifest.intended_failure_category]
                    if validation_passed
                    else None
                ),
            }
        )
        self.save(completed)

        return completed

    def collect_round(
        self,
        manifest: ExperimentManifest,
        runner: CollectionRunner,
        collection_session_id: str,
        round_index: int,
        targets: CollectionTargets,
    ) -> TelemetryObservation:
        if not manifest.is_validated:
            raise ExperimentValidationError(
                "A controlled experiment must pass independent validation before collection"
            )

        return runner.run_round(
            collection_session_id=collection_session_id,
            experiment_id=manifest.experiment_id,
            round_index=round_index,
            collector_profile=manifest.intended_failure_category,
            targets=targets,
            verified_incident_label=manifest.verified_incident_label,
            label_source=manifest.label_provenance,
            experiment_validation_method=manifest.validation_method,
            experiment_validated_at=manifest.validated_at,
        )

    def save(self, manifest: ExperimentManifest) -> Path:
        self.manifest_directory.mkdir(parents=True, exist_ok=True)
        destination = self.manifest_directory / f"{manifest.experiment_id}.json"
        destination.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

        return destination

    @staticmethod
    def load(path: str | Path) -> ExperimentManifest:
        return ExperimentManifest.model_validate_json(
            Path(path).read_text(encoding="utf-8")
        )

    def _now(self) -> datetime:
        timestamp = self.clock()
        return (
            timestamp.replace(tzinfo=timezone.utc)
            if timestamp.tzinfo is None
            else timestamp
        )
