"""Independent validation records for controlled PRISM experiments."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


EXPERIMENT_SCENARIOS = {
    "baseline",
    "dns_failure",
    "network_failure",
    "http_failure",
    "high_latency",
    "db_lock_contention",
}

VERIFIED_LABELS = {
    "baseline": "healthy",
    "dns_failure": "dns_failure",
    "network_failure": "network_failure",
    "http_failure": "http_failure",
    "high_latency": "application_latency",
    "db_lock_contention": "db_lock_contention",
}


class ExperimentManifest(BaseModel):
    """A separately validated experiment record; not a PRISM prediction."""

    experiment_id: str
    intended_failure_category: Literal[
        "baseline",
        "dns_failure",
        "network_failure",
        "http_failure",
        "high_latency",
        "db_lock_contention",
    ]
    fault_configuration: dict[str, str]
    validation_method: str
    experiment_started_at: datetime
    experiment_ended_at: Optional[datetime] = None
    validation_passed: bool = False
    validated_at: Optional[datetime] = None
    label_provenance: Literal["experiment_manifest"] = "experiment_manifest"
    verified_incident_label: Optional[str] = None

    @property
    def is_validated(self) -> bool:
        return (
            self.validation_passed
            and self.validated_at is not None
            and self.experiment_ended_at is not None
            and self.verified_incident_label is not None
        )
