import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from backend.collection.runner import (
    CollectionRunner,
    CollectionTargets,
    CollectorFunctions,
)
from backend.experiments.controller import (
    ExperimentController,
    ExperimentValidationError,
)
from backend.experiments.docker_controller import (
    EXPERIMENT_DNS_SERVER,
    ExperimentDnsResolutionError,
    SCENARIO_TARGETS,
    experiment_collector_functions,
    validate_scenario,
    wait_for_lock_contention,
)
from backend.models.schema import DiagnosticResult
from backend.telemetry.persistence import SQLiteObservationStore


class ManualClock:
    def __init__(self):
        self.value = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self):
        current = self.value
        self.value += timedelta(seconds=1)
        return current


def successful_collector_functions():
    return CollectorFunctions(
        dns=lambda target: DiagnosticResult(
            diagnostic="dns",
            target=target,
            success=True,
            metrics={"ip_addresses": ["192.0.2.1"], "resolution_time_ms": 1.0},
        ),
        ping=lambda target, count: DiagnosticResult(
            diagnostic="ping",
            target=target,
            success=True,
            metrics={"packet_loss_percent": 0.0, "average_latency_ms": 1.0},
        ),
        http=lambda target: DiagnosticResult(
            diagnostic="http",
            target=target,
            success=True,
            metrics={"status_code": 200, "response_time_ms": 1.0},
        ),
        database=lambda target: DiagnosticResult(
            diagnostic="database",
            target=target,
            success=True,
            metrics={"lock_contention": False, "lock_wait_ms": 0.0},
        ),
    )


class ExperimentControllerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.clock = ManualClock()
        self.controller = ExperimentController(
            self.root / "manifests",
            clock=self.clock.now,
        )
        self.runner = CollectionRunner(
            SQLiteObservationStore(self.root / "telemetry.sqlite3"),
            collectors=successful_collector_functions(),
            clock=self.clock.now,
        )
        self.targets = CollectionTargets(
            dns_host="local.test",
            ping_host="local.test",
            http_url="http://local.test",
        )

    def test_validated_experiment_persists_independent_label_metadata(self):
        manifest = self.controller.start(
            "http_failure",
            {"response_status": "503"},
            "independent_http_status_check",
        )
        validated = self.controller.validate(manifest, lambda: True)
        observation = self.controller.collect_round(
            validated,
            self.runner,
            "session-1",
            1,
            self.targets,
        )

        self.assertTrue(validated.is_validated)
        self.assertEqual(
            observation.verified_incident_label,
            "http_failure",
        )
        self.assertEqual(observation.label_source, "experiment_manifest")
        self.assertEqual(
            observation.experiment_validation_method,
            "independent_http_status_check",
        )
        self.assertEqual(observation.engine_predicted_diagnosis, None)
        self.assertTrue((self.root / "manifests" / f"{manifest.experiment_id}.json").exists())

    def test_unvalidated_experiment_cannot_collect_or_receive_label(self):
        manifest = self.controller.start(
            "dns_failure",
            {"dns_response": "NXDOMAIN"},
            "independent_dns_lookup",
        )
        failed = self.controller.validate(manifest, lambda: False)

        self.assertFalse(failed.is_validated)
        self.assertIsNone(failed.verified_incident_label)
        with self.assertRaises(ExperimentValidationError):
            self.controller.collect_round(
                failed,
                self.runner,
                "session-1",
                1,
                self.targets,
            )
        self.assertEqual(self.runner.store.list_observations(), [])

    def test_every_supported_scenario_maps_to_an_independent_label_after_validation(self):
        expected = {
            "baseline": "healthy",
            "dns_failure": "dns_failure",
            "network_failure": "network_failure",
            "http_failure": "http_failure",
            "high_latency": "application_latency",
            "db_lock_contention": "db_lock_contention",
        }

        for scenario, label in expected.items():
            with self.subTest(scenario=scenario):
                manifest = self.controller.start(
                    scenario,
                    {"scenario": scenario},
                    "independent_test_validation",
                )
                validated = self.controller.validate(manifest, lambda: True)
                self.assertEqual(validated.verified_incident_label, label)


class DockerEnvironmentSafetyTests(unittest.TestCase):
    def test_compose_environment_has_no_published_ports_or_host_networking(self):
        compose_file = Path(__file__).parents[1] / "docker-compose.experiments.yml"
        content = compose_file.read_text(encoding="utf-8")

        self.assertIn("internal: true", content)
        self.assertNotIn("network_mode: host", content)
        self.assertNotIn("ports:", content)
        self.assertIn("profiles: [\"manual\"]", content)

    def test_base_services_define_readiness_checks_and_controller_waits_for_them(self):
        compose_file = Path(__file__).parents[1] / "docker-compose.experiments.yml"
        content = compose_file.read_text(encoding="utf-8")

        self.assertIn("health :8080", (Path(__file__).parents[1] / "docker" / "dns" / "Corefile").read_text(encoding="utf-8"))
        self.assertIn("dig +short @127.0.0.1 healthy.prism.test A", content)
        self.assertIn("bind-tools", (Path(__file__).parents[1] / "docker" / "dns.Dockerfile").read_text(encoding="utf-8"))
        self.assertIn("pg_isready -U prism -d prism", content)
        self.assertIn("urlopen('http://127.0.0.1:8080/health'", content)
        self.assertGreaterEqual(content.count("condition: service_healthy"), 4)
        self.assertIn("dns:\n        condition: service_healthy", content)
        self.assertIn("http-service:\n        condition: service_healthy", content)
        self.assertIn("postgres:\n        condition: service_healthy", content)

    def test_coredns_compose_arguments_are_paired_with_an_executable_entrypoint(self):
        root = Path(__file__).parents[1]
        dockerfile = (root / "docker" / "dns.Dockerfile").read_text(
            encoding="utf-8"
        )
        compose = (root / "docker-compose.experiments.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn('ENTRYPOINT ["coredns"]', dockerfile)
        self.assertIn('CMD ["-conf", "/etc/coredns/Corefile"]', dockerfile)
        self.assertIn("command: -conf /etc/coredns/Corefile", compose)

    def test_controller_is_configured_for_the_isolated_coredns_service(self):
        root = Path(__file__).parents[1]
        compose = (root / "docker-compose.experiments.yml").read_text(encoding="utf-8")

        self.assertEqual(EXPERIMENT_DNS_SERVER, "172.30.0.53")
        self.assertIn("dns:\n      - 172.30.0.53", compose)
        controller = (
            root / "backend" / "experiments" / "docker_controller.py"
        ).read_text(encoding="utf-8")
        self.assertIn("PRISM_EXPERIMENT_DNS_SERVER", controller)

    def test_baseline_hostname_is_a_coredns_hosts_record(self):
        root = Path(__file__).parents[1]
        hosts = (root / "docker" / "dns" / "hosts").read_text(encoding="utf-8")
        corefile = (root / "docker" / "dns" / "Corefile").read_text(encoding="utf-8")

        self.assertEqual(SCENARIO_TARGETS["baseline"].dns_host, "healthy.prism.test")
        self.assertIn("172.30.0.10 healthy.prism.test", hosts)
        self.assertIn("hosts /etc/coredns/hosts", corefile)
        self.assertNotIn("fallthrough", corefile)
        self.assertNotIn("template IN", corefile)

    def test_each_non_dns_failure_hostname_has_a_local_record(self):
        root = Path(__file__).parents[1]
        hosts = (root / "docker" / "dns" / "hosts").read_text(encoding="utf-8")

        for scenario in (
            "baseline",
            "network_failure",
            "http_failure",
            "high_latency",
            "db_lock_contention",
        ):
            with self.subTest(scenario=scenario):
                self.assertIn(SCENARIO_TARGETS[scenario].dns_host, hosts)

    def test_explicit_runner_cleans_up_docker_resources_in_finally(self):
        script = (
            Path(__file__).parents[1]
            / "scripts"
            / "run-controlled-experiment.ps1"
        ).read_text(encoding="utf-8")

        self.assertIn("finally {", script)
        self.assertIn(
            "build dns http-service controller lock-holder lock-waiter",
            script,
        )
        self.assertIn(
            "--profile lock-contention --profile manual down -v --remove-orphans",
            script,
        )
        self.assertIn("down -v --remove-orphans", script)
        self.assertNotIn("New-NetFirewallRule", script)
        self.assertNotIn("Set-DnsClientServerAddress", script)


class DockerScenarioValidationTests(unittest.TestCase):
    def test_dns_failure_requires_nxdomain(self):
        with patch(
            "backend.experiments.docker_controller.resolve_experiment_hostname",
            side_effect=ExperimentDnsResolutionError("NXDOMAIN"),
        ):
            self.assertTrue(
                validate_scenario("dns_failure", SCENARIO_TARGETS["dns_failure"])
            )

    def test_network_failure_requires_resolution_and_unreachable_http(self):
        from requests import RequestException

        with (
            patch(
                "backend.experiments.docker_controller.resolve_experiment_hostname",
                return_value=["172.30.0.250"],
            ),
            patch(
                "backend.experiments.docker_controller._request_experiment_http",
                side_effect=RequestException("unreachable"),
            ),
        ):
            self.assertTrue(
                validate_scenario(
                    "network_failure",
                    SCENARIO_TARGETS["network_failure"],
                )
            )

    def test_http_failure_requires_503(self):
        response = Mock(status_code=503)
        with patch(
            "backend.experiments.docker_controller._request_experiment_http",
            return_value=response,
        ):
            self.assertTrue(
                validate_scenario("http_failure", SCENARIO_TARGETS["http_failure"])
            )

    def test_high_latency_requires_documented_delay_threshold(self):
        response = Mock(status_code=200)
        with (
            patch(
                "backend.experiments.docker_controller._request_experiment_http",
                return_value=response,
            ),
            patch(
                "backend.experiments.docker_controller.time.perf_counter",
                side_effect=[1.0, 2.0],
            ),
        ):
            self.assertTrue(
                validate_scenario("high_latency", SCENARIO_TARGETS["high_latency"])
            )

    def test_database_lock_requires_independent_waiting_session_check(self):
        with patch(
            "backend.experiments.docker_controller.wait_for_lock_contention",
            return_value=True,
        ) as wait_for_lock:
            with patch.dict("os.environ", {"PRISM_LOCK_SYNC_TIMEOUT_SECONDS": "12"}):
                self.assertTrue(
                    validate_scenario(
                        "db_lock_contention",
                        SCENARIO_TARGETS["db_lock_contention"],
                    )
                )
        wait_for_lock.assert_called_once_with(timeout_seconds=12.0)

    def test_baseline_requires_dns_http_and_database_health(self):
        cursor = Mock()
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        cursor.fetchone.return_value = (1,)
        connection = Mock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        connection.cursor.return_value = cursor
        response = Mock(status_code=200)

        with (
            patch(
                "backend.experiments.docker_controller.resolve_experiment_hostname",
                return_value=["172.30.0.10"],
            ),
            patch(
                "backend.experiments.docker_controller._request_experiment_http",
                return_value=response,
            ),
            patch(
                "backend.experiments.docker_controller.psycopg.connect",
                return_value=connection,
            ),
            patch.dict("os.environ", {"PRISM_DB_DSN": "safe-test-dsn"}),
        ):
            self.assertTrue(
                validate_scenario("baseline", SCENARIO_TARGETS["baseline"])
            )

    def test_unresolved_baseline_is_rejected_without_a_traceback(self):
        with patch(
            "backend.experiments.docker_controller.resolve_experiment_hostname",
            side_effect=ExperimentDnsResolutionError("unresolved baseline"),
        ):
            self.assertFalse(
                validate_scenario("baseline", SCENARIO_TARGETS["baseline"])
            )

    def test_controlled_collectors_resolve_through_coredns(self):
        collectors = experiment_collector_functions()
        self.assertEqual(collectors.dns.__name__, "run_experiment_dns_lookup")
        self.assertEqual(collectors.ping.__name__, "run_experiment_ping")
        self.assertEqual(collectors.http.__name__, "run_experiment_http_check")


class LockSynchronizationTests(unittest.TestCase):
    def _connection_with_rows(self, rows):
        cursor = Mock()
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        cursor.fetchone.side_effect = rows
        connection = Mock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        connection.cursor.return_value = cursor
        return connection, cursor

    def test_waits_for_holder_acquisition_and_waiter_lock_state(self):
        connection, cursor = self._connection_with_rows([
            (True, False),
            (True, True),
        ])
        elapsed = [0.0]

        def clock():
            return elapsed[0]

        def sleeper(seconds):
            elapsed[0] += seconds

        with (
            patch(
                "backend.experiments.docker_controller.psycopg.connect",
                return_value=connection,
            ),
            patch.dict("os.environ", {"PRISM_DB_DSN": "safe-test-dsn"}),
        ):
            self.assertTrue(
                wait_for_lock_contention(
                    timeout_seconds=2,
                    poll_interval_seconds=1,
                    clock=clock,
                    sleeper=sleeper,
                )
            )

        self.assertEqual(cursor.execute.call_count, 2)
        query = cursor.execute.call_args.args[0]
        self.assertIn("prism-lock-holder", query)
        self.assertIn("prism-lock-waiter", query)
        self.assertIn("wait_event_type = 'Lock'", query)

    def test_lock_wait_timeout_rejects_validation(self):
        connection, _ = self._connection_with_rows([(True, False)] * 3)
        elapsed = [0.0]

        def clock():
            return elapsed[0]

        def sleeper(seconds):
            elapsed[0] += seconds

        with (
            patch(
                "backend.experiments.docker_controller.psycopg.connect",
                return_value=connection,
            ),
            patch.dict("os.environ", {"PRISM_DB_DSN": "safe-test-dsn"}),
        ):
            self.assertFalse(
                wait_for_lock_contention(
                    timeout_seconds=2,
                    poll_interval_seconds=1,
                    clock=clock,
                    sleeper=sleeper,
                )
            )

    def test_lock_scripts_use_bounded_timeouts_and_finally_cleanup(self):
        root = Path(__file__).parents[1]
        holder = (root / "docker" / "lock_holder.py").read_text(encoding="utf-8")
        waiter = (root / "docker" / "lock_waiter.py").read_text(encoding="utf-8")

        self.assertIn("PRISM_LOCK_HOLD_TIMEOUT_SECONDS", holder)
        self.assertIn("idle_in_transaction_session_timeout", holder)
        self.assertIn("finally:", holder)
        self.assertIn("connection.rollback()", holder)
        self.assertIn("lock-holder-acquired", holder)
        self.assertIn("PRISM_LOCK_WAIT_TIMEOUT_SECONDS", waiter)
        self.assertIn("statement_timeout", waiter)
        self.assertIn("finally:", waiter)
        self.assertIn("connection.rollback()", waiter)
        self.assertIn("lock-waiter-attempting", waiter)


if __name__ == "__main__":
    unittest.main()
