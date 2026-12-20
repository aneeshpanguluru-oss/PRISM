"""Explicit campaign command; never runs during PRISM startup."""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.collection.campaign import CampaignRunner, CampaignStore, progress_report
def main():
 p=argparse.ArgumentParser(); p.add_argument("--scenario"); p.add_argument("--sessions", type=int); p.add_argument("--rounds", type=int); p.add_argument("--resume"); p.add_argument("--progress", action="store_true"); args=p.parse_args()
 root=Path(__file__).resolve().parents[1]; store=CampaignStore(root/"data"/"campaigns"); runner=CampaignRunner(store, root/"scripts"/"run-controlled-experiment.ps1")
 if args.progress: print(json.dumps(progress_report(root/"data"/"prism_telemetry.sqlite3", export_manifest=root/"data"/"ml_export"/"ml_dataset_manifest.json"), indent=2)); return
 campaign=store.load(args.resume) if args.resume else runner.create(args.scenario, args.sessions, args.rounds)
 runner.resume(campaign); print(campaign.campaign_id)
if __name__ == "__main__": main()
