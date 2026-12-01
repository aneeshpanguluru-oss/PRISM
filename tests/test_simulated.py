import unittest

from backend.engine.investigator import Investigator
from backend.main import InvestigationRequest, recover_simulated
from simulator.system import mitigate_system, simulate_system


class SimulatedInvestigationTests(unittest.TestCase):
    scenarios = {
        None: "healthy",
        "dns_failure": "dns_failure",
        "network_failure": "network_connectivity",
        "http_failure": "service_or_http_failure",
        "high_latency": "network_latency",
        "db_lock_contention": "db_lock_contention",
    }

    def test_each_scenario_reaches_its_expected_diagnosis(self):
        for failure, expected_diagnosis in self.scenarios.items():
            with self.subTest(failure=failure):
                report = Investigator().run_simulated_investigation(
                    target="test.local",
                    failure=failure,
                )
                self.assertEqual(report.final_diagnosis, expected_diagnosis)

    def test_recovery_appends_a_healthy_state(self):
        payload = recover_simulated(
            InvestigationRequest(
                target="test.local",
                failure="db_lock_contention",
            )
        )

        self.assertTrue(payload["recovery_applied"])
        self.assertTrue(payload["timeline"][-1]["healthy"])
        self.assertEqual(payload["timeline"][-1]["waiting_transactions"], 0)
        self.assertEqual(payload["timeline"][-1]["request_latency_ms"], 100.0)

    def test_recovery_helper_restores_a_healthy_system_state(self):
        failed_state = simulate_system("db_lock_contention")[-1]
        recovered_state = mitigate_system(failed_state)

        self.assertTrue(recovered_state.healthy)
        self.assertEqual(recovered_state.active_connections, 16)
        self.assertEqual(recovered_state.connection_pool_usage_percent, 32.0)


if __name__ == "__main__":
    unittest.main()
