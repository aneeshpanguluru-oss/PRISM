"""Explicit offline export; never runs during PRISM startup."""
import argparse
import sys
from pathlib import Path

# Python runs scripts with this directory first; add the project root so this
# explicit command works from any current directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ml.dataset import DatasetExporter, VerifiedDatasetBuilder
from backend.telemetry.persistence import SQLiteObservationStore
def main():
    parser = argparse.ArgumentParser(); parser.add_argument("--database", default="data/prism_telemetry.sqlite3"); parser.add_argument("--output", default="data/ml_export")
    args = parser.parse_args(); build = VerifiedDatasetBuilder().build(SQLiteObservationStore(args.database).list_observations()); print(DatasetExporter().export(build, args.output)["manifest"])
if __name__ == "__main__": main()
