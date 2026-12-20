"""Explicit all-scenario workflow. It never runs unless this script is called."""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.collection.campaign import CampaignRunner, CampaignStore
from backend.collection.workflow import UnifiedWorkflowRunner
def main():
 p=argparse.ArgumentParser(); p.add_argument("--sessions", type=int, required=True); p.add_argument("--rounds", type=int, required=True); p.add_argument("--resume"); args=p.parse_args()
 root=Path(__file__).resolve().parents[1]; store=CampaignStore(root/"data"/"campaigns")
 runner=CampaignRunner(store, root/"scripts"/"run-controlled-experiment.ps1", session_script=root/"scripts"/"run-controlled-session.ps1")
 workflow=UnifiedWorkflowRunner(runner, root/"data"/"prism_telemetry.sqlite3", root/"data"/"ml_export", root/"data"/"workflows")
 existing=workflow.load(args.resume) if args.resume else None
 print(json.dumps(workflow.run(args.sessions, args.rounds, existing), indent=2))
if __name__ == "__main__": main()
