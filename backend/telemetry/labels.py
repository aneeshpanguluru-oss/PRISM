"""Auditable canonical-label mapping for ML dataset exports."""

from dataclasses import dataclass


CANONICAL_LABELS = frozenset(
    {
        "healthy",
        "dns_failure",
        "network_failure",
        "http_failure",
        "application_latency",
        "db_lock_contention",
    }
)
LABEL_MAPPING_VERSION = "1.0.0"


@dataclass(frozen=True)
class CanonicalLabel:
    value: str
    reason: str | None = None


def canonicalize_label(
    verified_label: str | None,
    *,
    collector_profile: str | None,
) -> CanonicalLabel | None:
    """Map legacy labels at export time without changing source telemetry."""

    if verified_label in {
        "healthy",
        "dns_failure",
        "network_failure",
        "http_failure",
        "application_latency",
        "db_lock_contention",
    }:
        return CanonicalLabel(verified_label)

    if verified_label == "service_or_http_failure":
        return CanonicalLabel(
            "http_failure",
            "Legacy verified label normalized for the canonical ML taxonomy.",
        )

    if verified_label == "network_latency" and collector_profile == "high_latency":
        return CanonicalLabel(
            "application_latency",
            "The controlled high-latency scenario injects HTTP server delay, not network-path delay.",
        )

    return None
