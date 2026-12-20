import tempfile
import unittest
from pathlib import Path

from backend.collection.campaign import CampaignRunner, CampaignStore
from backend.collection.workflow import SCENARIO_ORDER, UnifiedWorkflowRunner

class Result:
    def __init__(self, code): self.returncode = code

class WorkflowTests(unittest.TestCase):
    def make(self, codes):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name); self.calls=[]
        def execute(command, **_): self.calls.append(command); return Result(codes.pop(0) if codes else 0)
        campaign=CampaignRunner(CampaignStore(root/"campaigns"), "C:/fake.ps1", execute=execute, sleeper=lambda _:None, clock=lambda:0)
        # A mock exporter writes deterministic verified data without touching real telemetry.
        class Exporter:
            def export(self, build, destination):
                from backend.ml.dataset import DatasetExporter
                return DatasetExporter().export(build, destination)
        return UnifiedWorkflowRunner(campaign, root/"telemetry.sqlite3", root/"export", root/"workflows", exporter=Exporter)
    def test_runs_all_scenarios_sequentially_and_reports_campaigns(self):
        workflow=self.make([0]*6); report=workflow.run(1,1)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(tuple(report["campaign_ids"]), SCENARIO_ORDER)
        self.assertEqual(len(self.calls), 6)
    def test_stops_at_first_failed_scenario_without_running_later_ones(self):
        workflow=self.make([0,1]); report=workflow.run(1,1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failed_scenario"], "dns_failure")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(report["failed_rounds"], 1)
    def test_resume_reuses_existing_campaign_without_duplicate_completed_round(self):
        workflow=self.make([1, 0, 0, 0, 0, 0, 0]); failed=workflow.run(1,1)
        resumed=workflow.load(failed["workflow_id"]); report=workflow.run(1,1,resumed)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(len(self.calls), 7)

    def test_optimized_workflow_builds_images_once_across_resume(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name); calls = []
        def execute(command, **_):
            calls.append(command); return Result(0)
        campaign = CampaignRunner(
            CampaignStore(root / "campaigns"), "C:/fake.ps1", execute=execute,
            sleeper=lambda _: None, clock=lambda: 0, session_script="C:/session.ps1",
        )
        workflow = UnifiedWorkflowRunner(campaign, root / "telemetry.sqlite3", root / "export", root / "workflows")
        report = workflow.run(1, 1)
        resumed = workflow.load(report["workflow_id"])
        workflow.run(1, 1, resumed)
        actions = [call[call.index("-Action") + 1] for call in calls]
        self.assertEqual(actions.count("BuildImages"), 1)

if __name__ == "__main__": unittest.main()
