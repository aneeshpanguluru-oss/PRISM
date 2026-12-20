import tempfile
import unittest
from pathlib import Path

from backend.collection.campaign import CampaignRunner, CampaignStore

class Result:
    def __init__(self, code, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = code, stdout, stderr

class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.calls, self.time = [], [0.0]
        def execute(command, **_): self.calls.append(command); return Result(0)
        self.runner = CampaignRunner(CampaignStore(self.temp.name), "C:/fake/run.ps1", execute=execute, sleeper=lambda seconds: self.time.__setitem__(0, self.time[0]+seconds), clock=lambda: self.time[0])
    def test_unique_independent_sessions_and_round_indexes(self):
        campaign = self.runner.create("baseline", 2, 2); self.runner.resume(campaign)
        self.assertEqual(len(set(campaign.session_ids)), 2); self.assertEqual(len(self.calls), 4)
        self.assertEqual({call[-1] for call in self.calls}, {"1", "2"})
    def test_resume_skips_completed_rounds_and_preserves_failed_status(self):
        campaign = self.runner.create("dns_failure", 1, 2)
        campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)] = {"status":"completed"}
        self.runner.resume(campaign)
        self.assertEqual(len(self.calls), 1); self.assertEqual(campaign.rounds[campaign.path_key(campaign.session_ids[0], 2)]["status"], "completed")
    def test_round_limit_and_unknown_profile_are_rejected(self):
        with self.assertRaises(ValueError): self.runner.create("unknown", 1, 1)
        with self.assertRaises(ValueError): self.runner.create("baseline", 1, 11)
    def test_failed_runner_round_is_recorded_without_claiming_completion(self):
        self.runner.execute = lambda *_, **__: Result(1, stderr="dependency failed: dns unhealthy")
        campaign = self.runner.create("http_failure", 1, 1); self.runner.resume(campaign)
        state = campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)]
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["failure_stage"], "service_readiness")
        self.assertEqual(state["stderr_tail"], ["dependency failed: dns unhealthy"])
    def test_failed_runner_stdout_only_and_sanitization_are_bounded(self):
        output = "\n".join([f"line {index}" for index in range(105)] + ["postgresql://user:password@private-host/db", "token=unsafe"])
        self.runner.execute = lambda *_, **__: Result(1, stdout=output)
        campaign = self.runner.create("baseline", 1, 1); self.runner.resume(campaign)
        state = campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)]
        self.assertEqual(len(state["stdout_tail"]), 100)
        self.assertNotIn("password", "\n".join(state["stdout_tail"]))
        self.assertNotIn("unsafe", "\n".join(state["stdout_tail"]))
    def test_successful_runner_does_not_persist_diagnostics(self):
        campaign = self.runner.create("baseline", 1, 1); self.runner.resume(campaign)
        state = campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)]
        self.assertEqual(state["status"], "completed")
        self.assertNotIn("stdout_tail", state)

    def _session_runner(self, responder=None):
        calls = []
        def execute(command, **_):
            calls.append(command)
            return responder(command) if responder else Result(0)
        runner = CampaignRunner(
            CampaignStore(self.temp.name), "C:/fake/fallback.ps1", execute=execute,
            sleeper=lambda seconds: self.time.__setitem__(0, self.time[0] + seconds),
            clock=lambda: self.time[0], session_script="C:/fake/session.ps1",
        )
        return runner, calls

    @staticmethod
    def _action(command):
        return command[command.index("-Action") + 1]

    def test_session_lifecycle_starts_once_runs_all_rounds_then_cleans_up(self):
        runner, calls = self._session_runner()
        campaign = runner.create("baseline", 1, 2)
        runner.resume(campaign, stop_on_failure=True)
        self.assertEqual([self._action(call) for call in calls], ["StartSession", "RunRound", "RunRound", "StopSession"])
        self.assertTrue(all(state["status"] == "completed" for state in campaign.rounds.values()))

    def test_failed_round_stops_subsequent_rounds_and_still_cleans_up(self):
        def fail_first_round(command):
            return Result(1, stderr="Controlled round failed") if self._action(command) == "RunRound" else Result(0)
        runner, calls = self._session_runner(fail_first_round)
        campaign = runner.create("dns_failure", 1, 2)
        runner.resume(campaign, stop_on_failure=True)
        self.assertEqual([self._action(call) for call in calls], ["StartSession", "RunRound", "StopSession"])
        self.assertEqual(campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)]["status"], "failed")
        self.assertNotIn(campaign.path_key(campaign.session_ids[0], 2), campaign.rounds)

    def test_interruption_still_cleans_up_session(self):
        def interrupt(command):
            if self._action(command) == "RunRound": raise KeyboardInterrupt()
            return Result(0)
        runner, calls = self._session_runner(interrupt)
        campaign = runner.create("http_failure", 1, 1)
        with self.assertRaises(KeyboardInterrupt): runner.resume(campaign, stop_on_failure=True)
        self.assertEqual([self._action(call) for call in calls], ["StartSession", "RunRound", "StopSession"])

    def test_failed_session_start_is_recorded_and_cleanup_is_attempted(self):
        def start_failure(command):
            return Result(1, stderr="dependency failed: postgres unhealthy") if self._action(command) == "StartSession" else Result(0)
        runner, calls = self._session_runner(start_failure)
        campaign = runner.create("baseline", 1, 1)
        runner.resume(campaign, stop_on_failure=True)
        self.assertEqual([self._action(call) for call in calls], ["StartSession", "StopSession"])
        self.assertEqual(campaign.rounds[campaign.path_key(campaign.session_ids[0], 1)]["failure_stage"], "service_readiness")

    def test_resume_uses_fresh_session_environment_without_repeating_completed_round(self):
        runner, calls = self._session_runner()
        campaign = runner.create("network_failure", 1, 2)
        first_key = campaign.path_key(campaign.session_ids[0], 1)
        campaign.rounds[first_key] = {"status": "completed"}
        runner.resume(campaign, stop_on_failure=True)
        self.assertEqual([self._action(call) for call in calls], ["StartSession", "RunRound", "StopSession"])
        run = calls[1]
        self.assertEqual(run[run.index("-RoundIndex") + 1], "2")

    def test_sessions_are_isolated_with_distinct_compose_session_ids(self):
        runner, calls = self._session_runner()
        campaign = runner.create("baseline", 2, 1)
        runner.resume(campaign, stop_on_failure=True)
        starts = [call for call in calls if self._action(call) == "StartSession"]
        self.assertEqual(len(starts), 2)
        self.assertEqual({call[call.index("-SessionId") + 1] for call in starts}, set(campaign.session_ids))

    def test_session_harness_resets_lock_workers_and_checks_for_residual_transactions(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "run-controlled-session.ps1"
        contents = script.read_text(encoding="utf-8")
        self.assertIn("rm -fsv lock-holder lock-waiter", contents)
        self.assertIn("pg_stat_activity", contents)
        self.assertIn("Residual PostgreSQL lock-worker state detected", contents)
        self.assertIn("rm -f /state/lock-holder-acquired /state/lock-waiter-attempting", contents)
        self.assertIn("Residual lock-worker marker state detected", contents)

if __name__ == "__main__": unittest.main()
