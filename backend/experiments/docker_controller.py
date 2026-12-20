"""Explicit Docker experiment entry point; never invoked by PRISM startup."""

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

import dns.exception
import dns.resolver
import psycopg
import requests

from backend.collection.runner import CollectionRunner, CollectionTargets, CollectorFunctions
from backend.diagnostics.database import check_database
from backend.diagnostics.ping import run_ping
from backend.experiments.controller import ExperimentController
from backend.models.schema import DiagnosticResult
from backend.telemetry.persistence import SQLiteObservationStore


HIGH_LATENCY_VALIDATION_THRESHOLD_MS = 900
DEFAULT_LOCK_SYNC_TIMEOUT_SECONDS = 30
LOCK_SYNC_POLL_INTERVAL_SECONDS = 0.5
EXPERIMENT_DNS_SERVER = "172.30.0.53"
EXPERIMENT_DNS_TIMEOUT_SECONDS = 2


class ExperimentDnsResolutionError(RuntimeError):
    """Raised when the isolated CoreDNS server cannot resolve a test name."""


def _validation_failure(scenario: str, reason: str) -> bool:
    """Report bounded validation diagnostics without retaining target data."""

    print(f"Controlled validation failed for {scenario}: {reason}", file=sys.stderr)
    return False


SCENARIO_TARGETS = {
    "baseline": CollectionTargets(
        dns_host="healthy.prism.test",
        ping_host="healthy.prism.test",
        http_url="http://healthy.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
    "dns_failure": CollectionTargets(
        dns_host="missing.prism.test",
        ping_host="missing.prism.test",
        http_url="http://missing.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
    "network_failure": CollectionTargets(
        dns_host="network-failure.prism.test",
        ping_host="network-failure.prism.test",
        http_url="http://network-failure.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
    "http_failure": CollectionTargets(
        dns_host="http-failure.prism.test",
        ping_host="http-failure.prism.test",
        http_url="http://http-failure.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
    "high_latency": CollectionTargets(
        dns_host="high-latency.prism.test",
        ping_host="high-latency.prism.test",
        http_url="http://high-latency.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
    "db_lock_contention": CollectionTargets(
        dns_host="healthy.prism.test",
        ping_host="healthy.prism.test",
        http_url="http://healthy.prism.test:8080/health",
        database_target="db://experiment-postgres",
    ),
}


def resolve_experiment_hostname(hostname: str) -> list[str]:
    """Resolve only through the CoreDNS container, never host or external DNS."""

    nameserver = os.getenv("PRISM_EXPERIMENT_DNS_SERVER", EXPERIMENT_DNS_SERVER)
    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = [nameserver]
    resolver.timeout = EXPERIMENT_DNS_TIMEOUT_SECONDS
    resolver.lifetime = EXPERIMENT_DNS_TIMEOUT_SECONDS

    try:
        answers = resolver.resolve(hostname, "A", search=False)
        addresses = [answer.address for answer in answers]
    except dns.exception.DNSException as exc:
        raise ExperimentDnsResolutionError(
            f"CoreDNS at {nameserver} could not resolve {hostname} "
            f"({type(exc).__name__})"
        ) from exc

    if not addresses:
        raise ExperimentDnsResolutionError(
            f"CoreDNS at {nameserver} returned no A records for {hostname}"
        )

    return addresses


def run_experiment_dns_lookup(hostname: str) -> DiagnosticResult:
    """Collect DNS evidence from the isolated CoreDNS server explicitly."""

    started = time.perf_counter()
    try:
        addresses = resolve_experiment_hostname(hostname)
        return DiagnosticResult(
            diagnostic="dns",
            target=hostname,
            success=True,
            metrics={
                "ip_addresses": addresses,
                "resolution_time_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
    except ExperimentDnsResolutionError:
        return DiagnosticResult(
            diagnostic="dns",
            target=hostname,
            success=False,
            metrics={
                "ip_addresses": [],
                "resolution_time_ms": round((time.perf_counter() - started) * 1000, 2),
            },
            error="Controlled DNS resolution failed",
        )


def run_experiment_ping(hostname: str, count: int) -> DiagnosticResult:
    """Ping the address independently returned by CoreDNS."""

    try:
        result = run_ping(resolve_experiment_hostname(hostname)[0], count)
    except ExperimentDnsResolutionError:
        return DiagnosticResult(
            diagnostic="ping",
            target=hostname,
            success=False,
            metrics={"packet_loss_percent": None, "average_latency_ms": None},
            error="Controlled DNS resolution failed",
        )

    return result.model_copy(update={"target": hostname})


def _request_experiment_http(url: str, *, timeout: int):
    """Connect to a CoreDNS-resolved address while retaining the test Host header."""

    parsed = urlparse(url)
    if not parsed.hostname:
        raise ValueError("Experiment HTTP URL must include a hostname")

    address = resolve_experiment_hostname(parsed.hostname)[0]
    port = f":{parsed.port}" if parsed.port is not None else ""
    resolved_url = urlunparse(parsed._replace(netloc=f"{address}{port}"))

    return requests.get(resolved_url, timeout=timeout, headers={"Host": parsed.netloc})


def run_experiment_http_check(url: str) -> DiagnosticResult:
    """Collect HTTP evidence using an address proved by isolated CoreDNS."""

    started = time.perf_counter()
    try:
        response = _request_experiment_http(url, timeout=10)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        status_code = response.status_code
        success = 200 <= status_code < 400
        error = None if success else f"HTTP {status_code} - Server error"
        return DiagnosticResult(
            diagnostic="http",
            target=url,
            success=success,
            metrics={
                "status_code": status_code,
                "response_time_ms": elapsed_ms,
                "final_url": url,
            },
            error=error,
        )
    except ExperimentDnsResolutionError:
        return DiagnosticResult(
            diagnostic="http",
            target=url,
            success=False,
            metrics={},
            error="Controlled DNS resolution failed",
        )
    except requests.RequestException:
        return DiagnosticResult(
            diagnostic="http",
            target=url,
            success=False,
            metrics={},
            error="Controlled HTTP request failed",
        )


def experiment_collector_functions() -> CollectorFunctions:
    """Use explicit CoreDNS lookups only inside the Docker experiment harness."""

    return CollectorFunctions(
        dns=run_experiment_dns_lookup,
        ping=run_experiment_ping,
        http=run_experiment_http_check,
        database=check_database,
    )


def wait_for_lock_contention(
    *,
    timeout_seconds: float,
    poll_interval_seconds: float = LOCK_SYNC_POLL_INTERVAL_SECONDS,
    clock=time.monotonic,
    sleeper=time.sleep,
) -> bool:
    """Confirm both named transactions through PostgreSQL, with a hard bound."""

    deadline = clock() + timeout_seconds

    while clock() < deadline:
        try:
            with psycopg.connect(os.environ["PRISM_DB_DSN"]) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            EXISTS (
                                SELECT 1
                                FROM pg_stat_activity
                                WHERE datname = current_database()
                                  AND application_name = 'prism-lock-holder'
                                  AND xact_start IS NOT NULL
                            ) AS holder_has_transaction,
                            EXISTS (
                                SELECT 1
                                FROM pg_stat_activity
                                WHERE datname = current_database()
                                  AND application_name = 'prism-lock-waiter'
                                  AND wait_event_type = 'Lock'
                            ) AS waiter_is_waiting;
                        """
                    )
                    row = cursor.fetchone()
        except psycopg.Error:
            return False

        if row == (True, True):
            return True

        sleeper(poll_interval_seconds)

    return False


def validate_scenario(scenario: str, targets: CollectionTargets) -> bool:
    """Use independent standard-library/driver checks, not PRISM predictions."""

    if scenario == "dns_failure":
        try:
            resolve_experiment_hostname(targets.dns_host)
        except ExperimentDnsResolutionError:
            return True
        return False

    if scenario == "network_failure":
        try:
            resolve_experiment_hostname(targets.dns_host)
            _request_experiment_http(targets.http_url, timeout=3)
        except ExperimentDnsResolutionError as exc:
            return _validation_failure(scenario, str(exc))
        except requests.RequestException:
            return True
        return False

    if scenario == "http_failure":
        try:
            return _request_experiment_http(targets.http_url, timeout=3).status_code == 503
        except ExperimentDnsResolutionError as exc:
            return _validation_failure(scenario, str(exc))
        except requests.RequestException:
            return _validation_failure(scenario, "the controlled HTTP request failed")

    if scenario == "high_latency":
        try:
            started = time.perf_counter()
            response = _request_experiment_http(targets.http_url, timeout=3)
            elapsed_ms = (time.perf_counter() - started) * 1000
            return (
                response.status_code == 200
                and elapsed_ms >= HIGH_LATENCY_VALIDATION_THRESHOLD_MS
            )
        except ExperimentDnsResolutionError as exc:
            return _validation_failure(scenario, str(exc))
        except requests.RequestException:
            return _validation_failure(scenario, "the controlled HTTP request failed")

    if scenario == "db_lock_contention":
        timeout_seconds = float(
            os.getenv(
                "PRISM_LOCK_SYNC_TIMEOUT_SECONDS",
                str(DEFAULT_LOCK_SYNC_TIMEOUT_SECONDS),
            )
        )
        return wait_for_lock_contention(timeout_seconds=timeout_seconds)

    try:
        dns_is_healthy = bool(resolve_experiment_hostname(targets.dns_host))
        http_is_healthy = _request_experiment_http(targets.http_url, timeout=3).status_code == 200
        with psycopg.connect(os.environ["PRISM_DB_DSN"]) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1;")
                database_is_healthy = cursor.fetchone() == (1,)
        return dns_is_healthy and http_is_healthy and database_is_healthy
    except ExperimentDnsResolutionError as exc:
        return _validation_failure(scenario, str(exc))
    except requests.RequestException:
        return _validation_failure(scenario, "the baseline HTTP health request failed")
    except psycopg.Error:
        return _validation_failure(scenario, "the baseline database query failed")


def main():
    scenario = os.getenv("PRISM_EXPERIMENT_SCENARIO", "baseline")
    targets = SCENARIO_TARGETS[scenario]
    data_directory = Path("/workspace/data")
    controller = ExperimentController(data_directory / "experiments")
    manifest = controller.start(
        scenario=scenario,
        fault_configuration={
            "environment": "docker_internal_network",
            "scenario": scenario,
        },
        validation_method="independent_container_validation",
    )
    manifest = controller.validate(
        manifest,
        lambda: validate_scenario(scenario, targets),
    )

    if not manifest.is_validated:
        raise SystemExit(
            "Experiment validation failed for "
            f"{scenario}; no verified label or telemetry was collected. "
            "The controller queried isolated CoreDNS at "
            f"{os.getenv('PRISM_EXPERIMENT_DNS_SERVER', EXPERIMENT_DNS_SERVER)}."
        )

    runner = CollectionRunner(
        SQLiteObservationStore(os.environ["PRISM_TELEMETRY_DB_PATH"]),
        collectors=experiment_collector_functions(),
    )
    observation = controller.collect_round(
        manifest=manifest,
        runner=runner,
        collection_session_id=os.getenv(
            "PRISM_COLLECTION_SESSION_ID",
            str(uuid4()),
        ),
        round_index=int(os.getenv("PRISM_COLLECTION_ROUND_INDEX", "1")),
        targets=targets,
    )
    print(observation.observation_id)


if __name__ == "__main__":
    main()
