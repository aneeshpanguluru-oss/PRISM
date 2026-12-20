"""Optional local SQLite persistence for anonymized telemetry observations."""

import json
import os
import sqlite3
from pathlib import Path

from backend.telemetry.schemas import TelemetryObservation


TELEMETRY_ENABLED_VALUES = {"1", "true", "yes", "on"}
DEFAULT_TELEMETRY_DB_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "prism_telemetry.sqlite3"
)


class SQLiteObservationStore:
    """Persist only serialized feature observations, never raw evidence."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)

    def persist(self, observation: TelemetryObservation) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

        connection = sqlite3.connect(self.database_path)
        try:
            self._ensure_schema(connection)
            connection.execute(
                """
                INSERT INTO telemetry_observations (
                    observation_id,
                    investigation_id,
                    observed_at,
                    telemetry_schema_version,
                    feature_schema_version,
                    investigation_source,
                    engine_predicted_diagnosis,
                    verified_incident_label,
                    label_source,
                    collection_session_id,
                    experiment_id,
                    round_index,
                    collector_profile,
                    collector_configuration_fingerprint,
                    experiment_validation_method,
                    experiment_validated_at,
                    features_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    observation.observation_id,
                    observation.investigation_id,
                    observation.observed_at.isoformat(),
                    observation.telemetry_schema_version,
                    observation.feature_schema_version,
                    observation.investigation_source,
                    observation.engine_predicted_diagnosis,
                    observation.verified_incident_label,
                    observation.label_source,
                    observation.collection_session_id,
                    observation.experiment_id,
                    observation.round_index,
                    observation.collector_profile,
                    observation.collector_configuration_fingerprint,
                    observation.experiment_validation_method,
                    (
                        observation.experiment_validated_at.isoformat()
                        if observation.experiment_validated_at
                        else None
                    ),
                    json.dumps(observation.features.model_dump()),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _ensure_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_observations (
                observation_id TEXT PRIMARY KEY,
                investigation_id TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                telemetry_schema_version TEXT NOT NULL DEFAULT '1.3.0',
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
                experiment_validation_method TEXT,
                experiment_validated_at TEXT,
                features_json TEXT NOT NULL
            )
            """
        )

        existing_columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(telemetry_observations)"
            )
        }
        migrations = {
            "telemetry_schema_version": (
                "TEXT NOT NULL DEFAULT '1.0.0'"
            ),
            "label_source": "TEXT",
            "collection_session_id": "TEXT",
            "experiment_id": "TEXT",
            "round_index": "INTEGER",
            "collector_profile": "TEXT",
            "collector_configuration_fingerprint": "TEXT",
            "experiment_validation_method": "TEXT",
            "experiment_validated_at": "TEXT",
        }

        for column, definition in migrations.items():
            if column not in existing_columns:
                connection.execute(
                    f"ALTER TABLE telemetry_observations ADD COLUMN {column} {definition}"
                )

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS telemetry_controlled_round_unique
            ON telemetry_observations (
                collection_session_id,
                round_index,
                collector_profile
            )
            WHERE collection_session_id IS NOT NULL
              AND round_index IS NOT NULL
              AND collector_profile IS NOT NULL
            """
        )

    def list_observations(self) -> list[dict]:
        """Return persisted metadata and features for local inspection/tests."""

        if not self.database_path.exists():
            return []

        connection = sqlite3.connect(self.database_path)
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM telemetry_observations ORDER BY observed_at"
            ).fetchall()
        finally:
            connection.close()

        return [
            {
                **dict(row),
                "features": json.loads(row["features_json"]),
            }
            for row in rows
        ]

    def collection_round_exists(
        self,
        collection_session_id: str,
        round_index: int,
        collector_profile: str,
    ) -> bool:
        if not self.database_path.exists():
            return False

        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                """
                SELECT 1
                FROM telemetry_observations
                WHERE collection_session_id = ?
                  AND round_index = ?
                  AND collector_profile = ?
                LIMIT 1
                """,
                (collection_session_id, round_index, collector_profile),
            ).fetchone()
        except sqlite3.Error:
            return False
        finally:
            connection.close()

        return row is not None

    def collection_round_count(self, collection_session_id: str) -> int:
        if not self.database_path.exists():
            return 0

        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                """
                SELECT count(*)
                FROM telemetry_observations
                WHERE collection_session_id = ?
                """,
                (collection_session_id,),
            ).fetchone()
        except sqlite3.Error:
            return 0
        finally:
            connection.close()

        return row[0] if row else 0

    def latest_collection_time(self, collection_session_id: str) -> str | None:
        if not self.database_path.exists():
            return None

        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                """
                SELECT observed_at
                FROM telemetry_observations
                WHERE collection_session_id = ?
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (collection_session_id,),
            ).fetchone()
        except sqlite3.Error:
            return None
        finally:
            connection.close()

        return row[0] if row else None


def telemetry_persistence_enabled() -> bool:
    value = os.getenv("PRISM_TELEMETRY_ENABLED", "").lower()
    return value in TELEMETRY_ENABLED_VALUES


def persist_observation_if_enabled(observation: TelemetryObservation) -> bool:
    """Persist when explicitly enabled; never interrupt an investigation."""

    if not telemetry_persistence_enabled():
        return False

    database_path = os.getenv(
        "PRISM_TELEMETRY_DB_PATH",
        str(DEFAULT_TELEMETRY_DB_PATH),
    )

    try:
        SQLiteObservationStore(database_path).persist(observation)
    except (OSError, sqlite3.Error):
        return False

    return True
