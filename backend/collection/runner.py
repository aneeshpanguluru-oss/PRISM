"""Safe, explicit collector orchestration for controlled telemetry rounds."""

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional
from uuid import uuid4

from backend.collection.profiles import (
    COLLECTION_PROFILES,
    DATABASE_COLLECTOR,
    NETWORK_COLLECTORS,
)
from backend.diagnostics.database import check_database
from backend.diagnostics.dns import run_dns_lookup
from backend.diagnostics.http import run_http_check
from backend.diagnostics.ping import run_ping
from backend.models.schema import DiagnosticResult
from backend.telemetry.features import FeatureExtractor
from backend.telemetry.persistence import SQLiteObservationStore
from backend.telemetry.schemas import TelemetryObservation


class CollectionSafetyError(ValueError):
    """Raised when a collection round violates its configured safety bounds."""


@dataclass(frozen=True)
class CollectionLimits:
    max_rounds_per_session: int = 10
    minimum_interval_seconds: int = 30
    ping_probe_count: int = 4
    database_query_limit: int = 3

    def __post_init__(self):
        if self.max_rounds_per_session != 10:
            raise ValueError("Controlled collection supports exactly 10 rounds")

        if self.minimum_interval_seconds < 30:
            raise ValueError("Minimum collection interval cannot be below 30 seconds")

        if self.ping_probe_count != 4:
            raise ValueError("Controlled collection must use four ping probes")

        if self.database_query_limit != 3:
            raise ValueError(
                "The current database collector performs three bounded queries"
            )


@dataclass(frozen=True)
class CollectionTargets:
    """Ephemeral target values. They are never written to telemetry storage."""

    dns_host: str
    ping_host: str
    http_url: str
    database_target: Optional[str] = None


@dataclass(frozen=True)
class CollectorFunctions:
    dns: Callable[[str], DiagnosticResult] = run_dns_lookup
    ping: Callable[[str, int], DiagnosticResult] = run_ping
    http: Callable[[str], DiagnosticResult] = run_http_check
    database: Callable[[str], DiagnosticResult] = check_database


class _TargetLockRegistry:
    """Process-local locks prevent concurrent collection against one target."""

    _guard = threading.Lock()
    _locks: dict[str, threading.Lock] = {}

    @classmethod
    def acquire(cls, target_key: str) -> threading.Lock | None:
        with cls._guard:
            lock = cls._locks.setdefault(target_key, threading.Lock())

        if not lock.acquire(blocking=False):
            return None

        return lock


class CollectionRunner:
    """Collect one bounded round without invoking the adaptive Investigator."""

    def __init__(
        self,
        store: SQLiteObservationStore,
        collectors: CollectorFunctions | None = None,
        limits: CollectionLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.store = store
        self.collectors = collectors or CollectorFunctions()
        self.limits = limits or CollectionLimits()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def run_round(
        self,
        *,
        collection_session_id: str,
        experiment_id: str,
        round_index: int,
        collector_profile: str,
        targets: CollectionTargets,
        verified_incident_label: str | None = None,
        label_source: str = "unverified",
        experiment_validation_method: str | None = None,
        experiment_validated_at: datetime | None = None,
    ) -> TelemetryObservation:
        self._validate_round(
            collection_session_id=collection_session_id,
            round_index=round_index,
            collector_profile=collector_profile,
        )

        target_lock = _TargetLockRegistry.acquire(self._target_lock_key(targets))
        if target_lock is None:
            raise CollectionSafetyError(
                "A collection round is already running against this test target"
            )

        try:
            evidence = self._collect_evidence(targets)
            observation = TelemetryObservation(
                observation_id=str(uuid4()),
                investigation_id=str(uuid4()),
                observed_at=self._now(),
                investigation_source="controlled_experiment",
                engine_predicted_diagnosis=None,
                verified_incident_label=verified_incident_label,
                label_source=label_source,
                collection_session_id=collection_session_id,
                experiment_id=experiment_id,
                round_index=round_index,
                collector_profile=collector_profile,
                collector_configuration_fingerprint=(
                    self._configuration_fingerprint(
                        collector_profile,
                        include_database=targets.database_target is not None,
                    )
                ),
                experiment_validation_method=experiment_validation_method,
                experiment_validated_at=experiment_validated_at,
                features=FeatureExtractor().extract(evidence),
            )
            try:
                self.store.persist(observation)
            except sqlite3.IntegrityError as exc:
                raise CollectionSafetyError(
                    "This controlled collection round already exists"
                ) from exc
        finally:
            target_lock.release()

        return observation

    def _validate_round(
        self,
        *,
        collection_session_id: str,
        round_index: int,
        collector_profile: str,
    ) -> None:
        if collector_profile not in COLLECTION_PROFILES:
            raise CollectionSafetyError(
                f"Unknown collector profile: {collector_profile}"
            )

        if not 1 <= round_index <= self.limits.max_rounds_per_session:
            raise CollectionSafetyError(
                "round_index must stay within the configured session limit"
            )

        if self.store.collection_round_exists(
            collection_session_id,
            round_index,
            collector_profile,
        ):
            raise CollectionSafetyError(
                "This session, round, and collector profile already exist"
            )

        if (
            self.store.collection_round_count(collection_session_id)
            >= self.limits.max_rounds_per_session
        ):
            raise CollectionSafetyError("Maximum rounds reached for this session")

        latest = self.store.latest_collection_time(collection_session_id)
        if latest is not None:
            elapsed = (self._now() - datetime.fromisoformat(latest)).total_seconds()
            if elapsed < self.limits.minimum_interval_seconds:
                raise CollectionSafetyError(
                    "Minimum interval between collection rounds has not elapsed"
                )

    def _collect_evidence(
        self,
        targets: CollectionTargets,
    ) -> list[DiagnosticResult]:
        evidence = [
            self.collectors.dns(targets.dns_host),
            self.collectors.ping(
                targets.ping_host,
                self.limits.ping_probe_count,
            ),
            self.collectors.http(targets.http_url),
        ]

        if targets.database_target is not None:
            evidence.append(self.collectors.database(targets.database_target))

        return evidence

    def _now(self) -> datetime:
        timestamp = self.clock()
        if timestamp.tzinfo is None:
            return timestamp.replace(tzinfo=timezone.utc)

        return timestamp

    def _configuration_fingerprint(
        self,
        collector_profile: str,
        *,
        include_database: bool,
    ) -> str:
        configuration = {
            "collector_profile": collector_profile,
            "collectors": [
                *NETWORK_COLLECTORS,
                *([DATABASE_COLLECTOR] if include_database else []),
            ],
            "database_query_limit": self.limits.database_query_limit,
            "http_requests_per_round": 1,
            "dns_lookups_per_round": 1,
            "ping_probe_count": self.limits.ping_probe_count,
        }
        encoded = json.dumps(configuration, sort_keys=True).encode("utf-8")

        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _target_lock_key(targets: CollectionTargets) -> str:
        # This key is only retained in process memory while a round is active.
        return "\x1f".join(
            value
            for value in (
                targets.dns_host,
                targets.ping_host,
                targets.http_url,
                targets.database_target or "",
            )
        )
