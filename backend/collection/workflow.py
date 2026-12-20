"""Explicit sequential all-scenarios workflow; never invoked by PRISM startup."""
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from backend.collection.campaign import CampaignRunner, progress_report
from backend.ml.dataset import DatasetExporter, VerifiedDatasetBuilder
from backend.telemetry.persistence import SQLiteObservationStore

SCENARIO_ORDER = (
    "baseline", "dns_failure", "network_failure", "http_failure",
    "high_latency", "db_lock_contention",
)

@dataclass
class Workflow:
    workflow_id: str
    scenario_campaigns: dict[str, str] = field(default_factory=dict)
    status: str = "created"
    failed_scenario: str | None = None
    images_prepared: bool = False

class UnifiedWorkflowRunner:
    """Compose existing safe campaigns; it never assigns labels or runs parallel."""
    def __init__(self, campaign_runner: CampaignRunner, telemetry_database, export_directory, workflow_store, exporter=DatasetExporter):
        self.campaign_runner, self.database = campaign_runner, Path(telemetry_database)
        self.export_directory, self.workflow_store, self.exporter = Path(export_directory), workflow_store, exporter
    def run(self, sessions, rounds, workflow=None):
        from uuid import uuid4
        workflow = workflow or Workflow(str(uuid4())); workflow.status = "running"; self._save(workflow)
        # The optimized harness pre-builds exactly once for this persisted
        # workflow.  The legacy runner is a compatible no-op here.
        if not workflow.images_prepared:
            self.campaign_runner.prepare_images()
            workflow.images_prepared = True
            self._save(workflow)
        for scenario in SCENARIO_ORDER:
            campaign_id = workflow.scenario_campaigns.get(scenario)
            if campaign_id:
                campaign = self.campaign_runner.store.load(campaign_id)
            else:
                campaign = self.campaign_runner.create(scenario, sessions, rounds)
                workflow.scenario_campaigns[scenario] = campaign.campaign_id; self._save(workflow)
            campaign = self.campaign_runner.resume(campaign, stop_on_failure=True)
            if any(round_state["status"] == "failed" for round_state in campaign.rounds.values()):
                workflow.status, workflow.failed_scenario = "failed", scenario; self._save(workflow); return self.report(workflow)
            self._export_and_verify()
        workflow.status = "completed"; self._save(workflow); return self.report(workflow)
    def _export_and_verify(self):
        build = VerifiedDatasetBuilder().build(SQLiteObservationStore(self.database).list_observations())
        paths = self.exporter().export(build, self.export_directory)
        manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
        actual = hashlib.sha256(paths["dataset"].read_bytes()).hexdigest()
        if actual != manifest.get("dataset_content_sha256"): raise RuntimeError("Dataset export hash verification failed")
        return manifest
    def report(self, workflow):
        manifest = self.export_directory / "ml_dataset_manifest.json"
        report = progress_report(self.database, export_manifest=manifest)
        report.update({"workflow_id": workflow.workflow_id, "status": workflow.status, "failed_scenario": workflow.failed_scenario, "campaign_ids": workflow.scenario_campaigns, "failed_rounds": 0, "skipped_rounds": 0})
        for campaign_id in workflow.scenario_campaigns.values():
            campaign = self.campaign_runner.store.load(campaign_id)
            report["failed_rounds"] += sum(item["status"] == "failed" for item in campaign.rounds.values())
            report["skipped_rounds"] += sum(item["status"] == "skipped" for item in campaign.rounds.values())
        return report
    def _save(self, workflow):
        self.workflow_store.mkdir(parents=True, exist_ok=True)
        (self.workflow_store / f"{workflow.workflow_id}.json").write_text(json.dumps(workflow.__dict__, indent=2, sort_keys=True), encoding="utf-8")
    def load(self, workflow_id):
        return Workflow(**json.loads((self.workflow_store / f"{workflow_id}.json").read_text(encoding="utf-8")))
