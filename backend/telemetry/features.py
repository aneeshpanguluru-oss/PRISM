"""Pure conversion of PRISM evidence into a versioned feature vector."""

from urllib.parse import urlparse

from backend.models.schema import DiagnosticResult
from backend.telemetry.schemas import FeatureVector


class FeatureExtractor:
    """Create a fixed-schema feature vector without persisting target data."""

    def extract(self, evidence: list[DiagnosticResult]) -> FeatureVector:
        latest = {
            result.diagnostic: result
            for result in evidence
        }

        dns = latest.get("dns")
        ping = latest.get("ping")
        http = latest.get("http")
        database = latest.get("database")

        dns_metrics = dns.metrics if dns else {}
        ping_metrics = ping.metrics if ping else {}
        http_metrics = http.metrics if http else {}
        database_metrics = database.metrics if database else {}

        http_redirected = self._http_redirected(http)

        return FeatureVector(
            diagnostic_count=len(evidence),
            dns_observed=dns is not None,
            dns_success=dns.success if dns else None,
            dns_success_missing=dns is None,
            dns_resolution_time_ms=dns_metrics.get("resolution_time_ms"),
            dns_resolution_time_ms_missing=(
                self._is_missing(dns_metrics.get("resolution_time_ms"))
            ),
            dns_address_count=self._address_count(dns_metrics),
            dns_address_count_missing=self._is_missing(
                dns_metrics.get("ip_addresses")
            ),
            ping_observed=ping is not None,
            ping_success=ping.success if ping else None,
            ping_success_missing=ping is None,
            ping_packet_loss_percent=ping_metrics.get("packet_loss_percent"),
            ping_packet_loss_percent_missing=(
                self._is_missing(ping_metrics.get("packet_loss_percent"))
            ),
            ping_average_latency_ms=ping_metrics.get("average_latency_ms"),
            ping_average_latency_ms_missing=(
                self._is_missing(ping_metrics.get("average_latency_ms"))
            ),
            http_observed=http is not None,
            http_success=http.success if http else None,
            http_success_missing=http is None,
            http_status_code=http_metrics.get("status_code"),
            http_status_code_missing=self._is_missing(http_metrics.get("status_code")),
            http_response_time_ms=http_metrics.get("response_time_ms"),
            http_response_time_ms_missing=(
                self._is_missing(http_metrics.get("response_time_ms"))
            ),
            http_redirected=http_redirected,
            http_redirected_missing=http_redirected is None,
            database_observed=database is not None,
            database_success=database.success if database else None,
            database_success_missing=database is None,
            database_connection_success=database_metrics.get(
                "database_connection_success"
            ),
            database_connection_success_missing=(
                self._is_missing(database_metrics.get("database_connection_success"))
            ),
            database_connection_time_ms=database_metrics.get(
                "database_connection_time_ms"
            ),
            database_connection_time_ms_missing=(
                self._is_missing(database_metrics.get("database_connection_time_ms"))
            ),
            database_query_response_time_ms=database_metrics.get(
                "database_query_response_time_ms"
            ),
            database_query_response_time_ms_missing=(
                self._is_missing(database_metrics.get("database_query_response_time_ms"))
            ),
            database_connection_failure_category=database_metrics.get(
                "database_connection_failure_category"
            ),
            database_connection_failure_category_missing=(
                self._is_missing(database_metrics.get("database_connection_failure_category"))
            ),
            database_lock_contention=database_metrics.get("lock_contention"),
            database_lock_contention_missing=(
                self._is_missing(database_metrics.get("lock_contention"))
            ),
            database_waiting_transactions=database_metrics.get(
                "waiting_transactions"
            ),
            database_waiting_transactions_missing=(
                self._is_missing(database_metrics.get("waiting_transactions"))
            ),
            database_waiting_sessions=database_metrics.get("waiting_sessions"),
            database_waiting_sessions_missing=(
                self._is_missing(database_metrics.get("waiting_sessions"))
            ),
            database_active_sessions=database_metrics.get("active_sessions"),
            database_active_sessions_missing=(
                self._is_missing(database_metrics.get("active_sessions"))
            ),
            database_lock_wait_ms=database_metrics.get("lock_wait_ms"),
            database_lock_wait_ms_missing=self._is_missing(database_metrics.get("lock_wait_ms")),
            database_connection_pool_usage_percent=database_metrics.get(
                "connection_pool_usage_percent"
            ),
            database_connection_pool_usage_percent_missing=(
                self._is_missing(database_metrics.get("connection_pool_usage_percent"))
            ),
        )

    @staticmethod
    def _address_count(metrics: dict) -> int | None:
        addresses = metrics.get("ip_addresses")
        if addresses is None:
            return None

        return len(addresses)

    @staticmethod
    def _is_missing(value: object) -> bool:
        return value is None

    @staticmethod
    def _http_redirected(result: DiagnosticResult | None) -> bool | None:
        if result is None:
            return None

        final_url = result.metrics.get("final_url")
        if final_url is None:
            return None

        # Compare only URL structure in memory. Neither URL is returned or
        # persisted in the feature vector.
        final = urlparse(str(final_url))
        original = urlparse(result.target)

        return (
            final.scheme != original.scheme
            or final.netloc != original.netloc
            or final.path != original.path
        )
