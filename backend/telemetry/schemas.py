"""Schemas for persisted PRISM diagnostic telemetry."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


FEATURE_SCHEMA_VERSION = "1.1.0"
TELEMETRY_SCHEMA_VERSION = "1.3.0"

INVESTIGATION_SOURCES = {"real", "simulated", "controlled_experiment"}
LABEL_SOURCES = {"unverified", "experiment_manifest", "incident_review"}


class FeatureVector(BaseModel):
    """Fixed-schema, target-free features derived from diagnostic evidence."""

    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    diagnostic_count: int = Field(ge=0)

    dns_observed: bool
    dns_success: Optional[bool] = None
    dns_success_missing: bool
    dns_resolution_time_ms: Optional[float] = Field(default=None, ge=0)
    dns_resolution_time_ms_missing: bool
    dns_address_count: Optional[int] = Field(default=None, ge=0)
    dns_address_count_missing: bool

    ping_observed: bool
    ping_success: Optional[bool] = None
    ping_success_missing: bool
    ping_packet_loss_percent: Optional[float] = Field(default=None, ge=0, le=100)
    ping_packet_loss_percent_missing: bool
    ping_average_latency_ms: Optional[float] = Field(default=None, ge=0)
    ping_average_latency_ms_missing: bool

    http_observed: bool
    http_success: Optional[bool] = None
    http_success_missing: bool
    http_status_code: Optional[int] = Field(default=None, ge=100, le=599)
    http_status_code_missing: bool
    http_response_time_ms: Optional[float] = Field(default=None, ge=0)
    http_response_time_ms_missing: bool
    http_redirected: Optional[bool] = None
    http_redirected_missing: bool

    database_observed: bool
    database_success: Optional[bool] = None
    database_success_missing: bool
    database_connection_success: Optional[bool] = None
    database_connection_success_missing: bool
    database_connection_time_ms: Optional[float] = Field(default=None, ge=0)
    database_connection_time_ms_missing: bool
    database_query_response_time_ms: Optional[float] = Field(default=None, ge=0)
    database_query_response_time_ms_missing: bool
    database_connection_failure_category: Optional[str] = None
    database_connection_failure_category_missing: bool
    database_lock_contention: Optional[bool] = None
    database_lock_contention_missing: bool
    database_waiting_transactions: Optional[int] = Field(default=None, ge=0)
    database_waiting_transactions_missing: bool
    database_waiting_sessions: Optional[int] = Field(default=None, ge=0)
    database_waiting_sessions_missing: bool
    database_active_sessions: Optional[int] = Field(default=None, ge=0)
    database_active_sessions_missing: bool
    database_lock_wait_ms: Optional[float] = Field(default=None, ge=0)
    database_lock_wait_ms_missing: bool
    database_connection_pool_usage_percent: Optional[float] = Field(
        default=None,
        ge=0,
        le=100,
    )
    database_connection_pool_usage_percent_missing: bool


FEATURE_FIELD_NAMES = tuple(FeatureVector.model_fields.keys())


class TelemetryObservation(BaseModel):
    """One persisted training candidate, independent of sensitive targets."""

    observation_id: str
    investigation_id: str
    observed_at: datetime
    telemetry_schema_version: str = TELEMETRY_SCHEMA_VERSION
    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    investigation_source: Literal[
        "real",
        "simulated",
        "controlled_experiment",
    ]
    engine_predicted_diagnosis: Optional[str] = None
    verified_incident_label: Optional[str] = None
    label_source: Literal[
        "unverified",
        "experiment_manifest",
        "incident_review",
    ] = "unverified"
    collection_session_id: Optional[str] = None
    experiment_id: Optional[str] = None
    round_index: Optional[int] = Field(default=None, ge=1, le=10)
    collector_profile: Optional[str] = None
    collector_configuration_fingerprint: Optional[str] = None
    experiment_validation_method: Optional[str] = None
    experiment_validated_at: Optional[datetime] = None
    features: FeatureVector

    @model_validator(mode="after")
    def validate_label_provenance(self):
        if (
            self.verified_incident_label is not None
            and self.label_source == "unverified"
        ):
            raise ValueError(
                "verified_incident_label requires an independent label_source"
            )

        return self
